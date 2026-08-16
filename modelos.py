"""
Modelos de datos de Cielo: roles, usuarios y estructuras de la base de datos.
"""
from enum import Enum
from datetime import datetime
from typing import Optional, Any
from pydantic import BaseModel, Field


class Rol(str, Enum):
    CREADOR = "creador"          # Jack: control total, puede modificar a Cielo
    RESPONSABLE = "responsable"  # aprueba, corrige, elimina
    OPERADOR = "operador"        # Mary, Roger: solo reportan


class Usuario(BaseModel):
    id: str
    nombre: str
    rol: Rol
    activo: bool = True


class UsuarioCreacion(BaseModel):
    nombre: str
    rol: Rol
    pin: str  # PIN en texto plano SOLO en este modelo de entrada; nunca se guarda así


class RegistroLeche(BaseModel):
    proveedor: str
    litros: float
    precio_litro: float
    fecha: datetime = Field(default_factory=datetime.utcnow)
    registrado_por: str
    confirmado: bool = False
    confirmado_por: Optional[str] = None
    confirmado_en: Optional[datetime] = None


class ReglaCreador(BaseModel):
    texto: str
    creada_en: datetime = Field(default_factory=datetime.utcnow)
    estado: str = "pendiente"  # pendiente | activa | rechazada


class PendienteConfirmacion(BaseModel):
    """
    Cualquier acción que necesite el 'sí, guárdalo' de un creador o
    responsable pasa por aquí antes de aplicarse de verdad.
    """
    usuario_id: str
    tipo: str          # "registro_leche" | "regla_creador" | etc.
    datos: dict[str, Any]
    resumen: str        # lo que Cielo le lee en voz alta al usuario
    creado_en: datetime = Field(default_factory=datetime.utcnow)


class AuditEvento(BaseModel):
    usuario_id: str
    usuario_nombre: str
    accion: str
    detalle: Any
    en: datetime = Field(default_factory=datetime.utcnow)

    class Config:
        # audit_log es de solo-append: nunca se edita ni se borra un evento
        frozen = True

# Nota sobre USUARIO_CREADOR:
# El PIN nunca se guarda en texto plano ni en este archivo. El hash real
# se genera una sola vez con seguridad.hashear_pin("tu-pin") y el
# resultado (una cadena bcrypt) se guarda como variable de entorno
# CREADOR_PIN_HASH, no en el código fuente.
