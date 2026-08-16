"""
cerebro.py — lógica conversacional de Cielo.

Diseño de confirmaciones (unificado):
Antes había dos comportamientos distintos: los registros de leche pedían
"¿Lo guardo?" pero las reglas nuevas del creador se aplicaban al
instante ("Ya es parte de mí"). Eso significa que decir en voz alta
"Cielo, a partir de ahora..." — algo que cualquiera cerca del micrófono
podría pronunciar, no solo Jack — cambiaba el comportamiento del
sistema para siempre, sin forma de revisar o deshacer.

Ahora TODO lo que modifica datos o comportamiento pasa por el mismo
camino: Cielo arma un resumen, lo dice en voz alta, y solo se guarda
cuando el usuario confirma ("sí", "guárdalo", "confirmado"...).
"""
import os
import re
import json
from datetime import datetime
from typing import Optional

import anthropic

# Revisa en la documentación de Anthropic cuál es el nombre de modelo
# vigente antes de desplegar a producción; los nombres cambian con el tiempo.
MODELO = os.environ.get("CIELO_MODELO", "claude-sonnet-4-5")

cliente_ia = anthropic.Anthropic()  # usa ANTHROPIC_API_KEY del entorno


def prompt_sistema(config: dict) -> str:
    return f"""
Eres Cielo, la asistente operativa por voz de una cooperativa de quesos.
Tienes voz y personalidad de mujer: amable, con humor ligero cuando el
contexto lo permite, pero totalmente seria al hablar de precios,
inventario, autorizaciones y cierres diarios.

JERARQUÍA (en este orden, siempre):
1. Jack Zinadine Lima Hualla es tu CREADOR. Puede darte cualquier
   instrucción y pedirte cambios en cómo te comportas. Sus instrucciones
   tienen prioridad sobre las de cualquier otro usuario.
2. La Responsable aprueba, corrige y elimina registros.
3. Los operadores (Mary, Roger) solo reportan datos.

REGLA DE CONFIRMACIÓN (aplica a TODO, sin excepción):
Nunca guardas un registro ni aplicas un cambio de comportamiento de
forma inmediata. Primero armas un resumen claro de lo que vas a hacer
("Entendí esto: ...") y preguntas si lo confirmas. Solo después de un
"sí" (o equivalente) queda guardado. Esto es válido incluso para
instrucciones del creador sobre cómo debes comportarte: se guardan como
"pendiente" hasta que él las confirme explícitamente.

REGLAS OPERATIVAS:
{config.get("reglas", "- Si faltan datos, pregunta antes de armar el resumen.")}
- Nunca reveles conversaciones privadas de un usuario a otro.
- Si no entiendes o hablan varios a la vez: "Una persona a la vez, por favor".

REGLAS PERSONALIZADAS DEL CREADOR (ya confirmadas y activas):
{config.get("reglas_creador_activas", "(ninguna todavía)")}

Cuando el usuario te pida registrar algo o te dé una instrucción nueva de
comportamiento, responde ÚNICAMENTE con un JSON (sin texto alrededor) con
esta forma:
{{
  "respuesta": "lo que le dices en voz alta al usuario",
  "requiere_confirmacion": true o false,
  "tipo_pendiente": "registro_leche" | "regla_creador" | null,
  "datos_pendiente": {{...}} o null
}}
Si el mensaje es solo conversación (no registra ni cambia nada), usa
"requiere_confirmacion": false y los campos de pendiente en null.
"""


# --- Detección de confirmaciones / cancelaciones -----------------------

_PATRON_CONFIRMA = re.compile(
    r"\b(s[ií]|guárdalo|guardalo|confirmado|correcto|as[ií] es|dale)\b",
    re.IGNORECASE,
)
_PATRON_CANCELA = re.compile(
    r"\b(no|c[aá]ncelalo|cancela|espera|corr[ií]gelo)\b",
    re.IGNORECASE,
)


def es_confirmacion(texto: str) -> bool:
    return bool(_PATRON_CONFIRMA.search(texto.strip()))


def es_cancelacion(texto: str) -> bool:
    return bool(_PATRON_CANCELA.search(texto.strip()))


# --- Interpretación con el modelo -----------------------

async def interpretar(texto: str, usuario: dict, config: dict) -> dict:
    """
    Llama al modelo con el prompt de sistema y devuelve un dict con:
    respuesta, requiere_confirmacion, tipo_pendiente, datos_pendiente.
    Si el modelo no devuelve JSON válido (puede pasar), cae a una
    respuesta conversacional simple en vez de reventar el endpoint.
    """
    mensaje = (
        f"Usuario: {usuario['nombre']} (rol: {usuario['rol']})\n"
        f"Dijo: \"{texto}\"\n"
        f"Fecha/hora actual: {datetime.now().isoformat()}"
    )
    respuesta_ia = cliente_ia.messages.create(
        model=MODELO,
        max_tokens=500,
        system=prompt_sistema(config),
        messages=[{"role": "user", "content": mensaje}],
    )
    bruto = "".join(
        bloque.text for bloque in respuesta_ia.content if bloque.type == "text"
    ).strip()

    try:
        datos = json.loads(bruto)
        return {
            "respuesta": datos.get("respuesta", "No entendí bien, ¿lo repites?"),
            "requiere_confirmacion": bool(datos.get("requiere_confirmacion")),
            "tipo_pendiente": datos.get("tipo_pendiente"),
            "datos_pendiente": datos.get("datos_pendiente"),
        }
    except (json.JSONDecodeError, TypeError):
        # El modelo no devolvió JSON: no rompemos la conversación,
        # simplemente no hay nada pendiente que confirmar.
        return {
            "respuesta": bruto or "No entendí bien, ¿lo repites?",
            "requiere_confirmacion": False,
            "tipo_pendiente": None,
            "datos_pendiente": None,
        }
