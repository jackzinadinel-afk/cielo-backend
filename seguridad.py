"""
Seguridad de Cielo: permisos por rol, manejo de PIN (bcrypt) y sesiones (JWT).
"""
import os
from datetime import datetime, timedelta
from typing import Optional

import bcrypt
from jose import jwt, JWTError
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer

# --- Permisos por rol -------------------------------------------------

PERMISOS: dict[str, set[str]] = {
    "creador": {"*"},  # todo: leer, ordenar, modificar personalidad, borrar, configurar
    "responsable": {
        "confirmar_registros", "corregir", "eliminar_a_papelera",
        "leer_conversaciones", "exportar_excel", "recibir_alertas",
    },
    "operador": {"reportar_datos", "conversar", "leer_propias_conversaciones"},
}


def puede(rol: str, accion: str) -> bool:
    """
    Antes: PERMISOS[rol] lanzaba KeyError con un rol desconocido.
    Ahora: un rol que no existe simplemente no puede hacer nada.
    """
    permisos_rol = PERMISOS.get(rol, set())
    return "*" in permisos_rol or accion in permisos_rol


# --- PIN (bcrypt) -------------------------------------------------

def hashear_pin(pin: str) -> str:
    return bcrypt.hashpw(pin.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verificar_pin(pin: str, pin_hash: str) -> bool:
    return bcrypt.checkpw(pin.encode("utf-8"), pin_hash.encode("utf-8"))


# --- Sesiones (JWT) -------------------------------------------------
# La clave NUNCA debe quedar escrita en el código: se lee del entorno.
# En desarrollo puedes exportarla tú mismo; en producción la pone el
# servidor donde despliegues el backend.
SECRET_KEY = os.environ.get("CIELO_SECRET_KEY")
ALGORITHM = "HS256"
EXPIRA_MINUTOS = 60 * 12  # 12 horas

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="login", auto_error=False)


def crear_token(usuario_id: str, nombre: str, rol: str) -> str:
    if not SECRET_KEY:
        raise RuntimeError(
            "Falta la variable de entorno CIELO_SECRET_KEY. "
            "Defínela antes de iniciar el backend."
        )
    payload = {
        "sub": usuario_id,
        "nombre": nombre,
        "rol": rol,
        "exp": datetime.utcnow() + timedelta(minutes=EXPIRA_MINUTOS),
    }
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def decodificar_token(token: str) -> Optional[dict]:
    if not SECRET_KEY:
        return None
    try:
        return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        return None


async def usuario_actual(token: str = Depends(oauth2_scheme)) -> dict:
    credenciales_invalidas = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Sesión inválida o expirada. Vuelve a ingresar tu PIN.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if not token:
        raise credenciales_invalidas
    datos = decodificar_token(token)
    if not datos:
        raise credenciales_invalidas
    return {"id": datos["sub"], "nombre": datos["nombre"], "rol": datos["rol"]}


def requiere_permiso(accion: str):
    """
    Uso: @app.post(...) async def endpoint(usuario=Depends(requiere_permiso("corregir")))
    """
    async def verificador(usuario: dict = Depends(usuario_actual)) -> dict:
        if not puede(usuario["rol"], accion):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Tu rol ({usuario['rol']}) no tiene permiso para: {accion}",
            )
        return usuario
    return verificador
