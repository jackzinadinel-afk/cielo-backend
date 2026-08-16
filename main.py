"""
main.py — servidor de Cielo.

Antes de correr esto necesitas estas variables de entorno (nunca las
escribas dentro del código fuente):

  CIELO_MONGO_URI      -> tu cadena de conexión de MongoDB Atlas
  CIELO_SECRET_KEY      -> una clave larga y aleatoria para firmar sesiones
  ANTHROPIC_API_KEY     -> tu clave de la API de Anthropic (para cerebro.py)

En Linux/Mac:
  export CIELO_MONGO_URI="mongodb+srv://usuario:clave@tu-cluster..."
  export CIELO_SECRET_KEY="genera-algo-largo-y-aleatorio-aqui"
  export ANTHROPIC_API_KEY="tu-clave"
"""
import os
from datetime import datetime
from typing import Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Depends, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel

import cerebro
from modelos import Usuario, UsuarioCreacion, RegistroLeche
from seguridad import (
    hashear_pin, verificar_pin, crear_token, usuario_actual, requiere_permiso,
)

MONGO_URI = os.environ.get("CIELO_MONGO_URI")
if not MONGO_URI:
    raise RuntimeError(
        "Falta la variable de entorno CIELO_MONGO_URI. "
        "No guardes la cadena de conexión directamente en el código."
    )

app = FastAPI(title="Cielo")

app.add_middleware(
    CORSMiddleware,
    allow_origins=os.environ.get("CIELO_ORIGENES_PERMITIDOS", "*").split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

db = AsyncIOMotorClient(MONGO_URI).cielo
# Colecciones: usuarios, registros, correcciones, conversaciones,
#              audit_log (solo-append), configuracion, pendientes,
#              sync_queue

conexiones_activas: dict[str, WebSocket] = {}


async def notificar(usuario_id: str, mensaje: dict):
    ws = conexiones_activas.get(usuario_id)
    if ws:
        await ws.send_json(mensaje)


async def auditar(usuario: dict, accion: str, detalle):
    await db.audit_log.insert_one({
        "usuario_id": usuario["id"],
        "usuario_nombre": usuario["nombre"],
        "accion": accion,
        "detalle": detalle,
        "en": datetime.utcnow(),
    })


# --- Autenticación -----------------------

class LoginEntrada(BaseModel):
    nombre: str
    pin: str


@app.post("/login")
async def login(entrada: LoginEntrada):
    usuario_db = await db.usuarios.find_one({"nombre": entrada.nombre, "activo": True})
    if not usuario_db or not verificar_pin(entrada.pin, usuario_db["pin_hash"]):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Nombre o PIN incorrecto")
    token = crear_token(str(usuario_db["_id"]), usuario_db["nombre"], usuario_db["rol"])
    return {"token": token, "nombre": usuario_db["nombre"], "rol": usuario_db["rol"]}


@app.post("/usuarios")
async def crear_usuario(nuevo: UsuarioCreacion, usuario=Depends(requiere_permiso("*"))):
    # Solo el creador (único rol con "*") puede dar de alta usuarios.
    existente = await db.usuarios.find_one({"nombre": nuevo.nombre})
    if existente:
        raise HTTPException(status_code=400, detail="Ya existe un usuario con ese nombre")
    doc = {
        "nombre": nuevo.nombre,
        "rol": nuevo.rol.value,
        "pin_hash": hashear_pin(nuevo.pin),
        "activo": True,
        "creado_en": datetime.utcnow(),
    }
    resultado = await db.usuarios.insert_one(doc)
    await auditar(usuario, "creo_usuario", {"nombre": nuevo.nombre, "rol": nuevo.rol.value})
    return {"id": str(resultado.inserted_id), "nombre": nuevo.nombre, "rol": nuevo.rol.value}


# --- WebSocket: avisos en tiempo real -----------------------

@app.websocket("/ws/{usuario_id}")
async def notificaciones(ws: WebSocket, usuario_id: str):
    await ws.accept()
    conexiones_activas[usuario_id] = ws
    try:
        while True:
            # Mantiene la conexión viva; este canal es solo de salida
            # (el servidor empuja avisos), así que solo esperamos el ping.
            await ws.receive_text()
    except WebSocketDisconnect:
        conexiones_activas.pop(usuario_id, None)


# --- Comando de voz: conversación + flujo de confirmación -----------------------

class ComandoEntrada(BaseModel):
    texto: str


@app.post("/comando")
async def comando(entrada: ComandoEntrada, usuario: dict = Depends(usuario_actual)):
    texto = entrada.texto.strip()

    pendiente = await db.pendientes.find_one({"usuario_id": usuario["id"]})

    # 1. ¿Hay algo esperando un "sí" o un "no" de este usuario?
    if pendiente:
        if cerebro.es_confirmacion(texto):
            await _aplicar_pendiente(pendiente, usuario)
            await db.pendientes.delete_one({"_id": pendiente["_id"]})
            return {"respuesta": f"Guardado ✅ {pendiente['resumen']}"}

        if cerebro.es_cancelacion(texto):
            await db.pendientes.delete_one({"_id": pendiente["_id"]})
            return {"respuesta": "Listo, no guardé nada. ¿Qué necesitas?"}

        # El usuario dijo otra cosa en vez de confirmar/cancelar:
        # se lo recordamos en vez de perder el pendiente en silencio.
        return {"respuesta": f"Todavía tengo esto por confirmar: {pendiente['resumen']} ¿Lo guardo o lo cancelo?"}

    # 2. No hay nada pendiente: interpretamos el mensaje normalmente.
    config = await db.configuracion.find_one({"_id": "cielo"}) or {}
    resultado = await cerebro.interpretar(texto, usuario, config)

    if resultado["requiere_confirmacion"] and resultado["tipo_pendiente"]:
        await db.pendientes.insert_one({
            "usuario_id": usuario["id"],
            "tipo": resultado["tipo_pendiente"],
            "datos": resultado["datos_pendiente"] or {},
            "resumen": resultado["respuesta"],
            "creado_en": datetime.utcnow(),
        })

    await db.conversaciones.insert_one({
        "usuario_id": usuario["id"],
        "usuario_nombre": usuario["nombre"],
        "dijo": texto,
        "respondio": resultado["respuesta"],
        "en": datetime.utcnow(),
    })

    return {"respuesta": resultado["respuesta"]}


async def _aplicar_pendiente(pendiente: dict, usuario: dict):
    tipo = pendiente["tipo"]
    datos = pendiente["datos"]

    if tipo == "registro_leche":
        registro = RegistroLeche(
            **datos,
            registrado_por=usuario["id"],
            confirmado=True,
            confirmado_por=usuario["id"],
            confirmado_en=datetime.utcnow(),
        )
        resultado = await db.registros.insert_one(registro.model_dump())
        await auditar(usuario, "confirmo_registro", datos)
        # Avisa a la Responsable y al creador si están conectados.
        responsables = db.usuarios.find({"rol": {"$in": ["responsable", "creador"]}})
        async for r in responsables:
            await notificar(str(r["_id"]), {
                "tipo": "nuevo_registro",
                "registro_id": str(resultado.inserted_id),
                "resumen": pendiente["resumen"],
            })

    elif tipo == "regla_creador":
        await db.configuracion.update_one(
            {"_id": "cielo"},
            {"$push": {"reglas_creador_activas": datos.get("regla", pendiente["resumen"])}},
            upsert=True,
        )
        await auditar(usuario, "modifico_a_cielo", datos)

    else:
        await auditar(usuario, f"pendiente_tipo_desconocido:{tipo}", datos)


# --- Registros: confirmación directa desde la app (no solo por voz) -----------------------

@app.post("/registros/confirmar")
async def confirmar_registro(registro_id: str, usuario: dict = Depends(requiere_permiso("confirmar_registros"))):
    resultado = await db.registros.update_one(
        {"_id": registro_id},
        {"$set": {
            "confirmado": True,
            "confirmado_por": usuario["id"],
            "confirmado_en": datetime.utcnow(),
        }},
    )
    if resultado.matched_count == 0:
        raise HTTPException(status_code=404, detail="Registro no encontrado")
    await auditar(usuario, "confirmo_registro_manual", {"registro_id": registro_id})
    return {"ok": True}


@app.get("/salud")
async def salud():
    return {"estado": "ok"}
