"""Barbería: funciones que llaman a los workflows de n8n (balberia_homelo) + interfaz Streamlit.

Ejecutar:  streamlit run main.py
"""
import os
import re
from datetime import date, time
from typing import Optional
from uuid import uuid4

import requests
import streamlit as st

try:  # solo para desarrollo local; en Streamlit Cloud los valores vienen de Secrets
    from dotenv import load_dotenv

    load_dotenv()  # lee .env (no pisa variables ya definidas)
except ImportError:
    pass


# =====================================================================
#  Errores propios
# =====================================================================
class ErrorBarberia(Exception):
    """Base: el mensaje siempre es apto para mostrarse al usuario."""


class ErrorValidacion(ErrorBarberia):
    pass


class HorarioOcupado(ErrorBarberia):
    pass


class CitaNoEncontrada(ErrorBarberia):
    pass


class InformeNoConfigurado(ErrorBarberia):
    pass


class ErrorN8N(ErrorBarberia):
    pass


# =====================================================================
#  Capa n8n (sin Streamlit: se puede importar y probar sola)
# =====================================================================
RE_HORA = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
RE_TELEFONO = re.compile(r"^\+\d{8,15}$")  # Twilio exige E.164 (Perú: +51 + 9 dígitos)


def _base() -> str:
    return os.getenv("N8N_BASE_URL", "http://localhost:5678").strip().rstrip("/")


def llamar_n8n(ruta: str, payload: dict, timeout: float = 30) -> dict:
    prefijo = "webhook-test" if os.getenv("N8N_MODE") == "test" else "webhook"
    token = (os.getenv("N8N_TOKEN") or "").strip()  # valor de tu credencial Header Auth
    nombre = (os.getenv("N8N_HEADER") or "").strip() or "X-API-Key"  # debe coincidir con el "Name"
    headers = {nombre: token} if token else {}
    try:
        r = requests.post(f"{_base()}/{prefijo}/{ruta}", json=payload, headers=headers, timeout=timeout)
    except requests.exceptions.Timeout:
        raise ErrorN8N("n8n tardó demasiado en responder")
    except requests.exceptions.RequestException:
        raise ErrorN8N(f"No se pudo conectar con n8n en {_base()}")

    if r.status_code in (401, 403):
        raise ErrorN8N("n8n rechazó las credenciales: revisa N8N_TOKEN y que N8N_HEADER coincida "
                       "con el nombre (Name) de tu credencial Header Auth")
    if r.status_code == 404:
        raise ErrorN8N("n8n respondió 404: ¿el workflow está activo? (o falta 'Listen for test event')")
    if r.status_code >= 400:
        raise ErrorN8N(f"n8n respondió {r.status_code}; revisa la pestaña Executions")
    try:
        data = r.json()
    except ValueError:
        raise ErrorN8N("n8n no devolvió JSON")
    if not isinstance(data, dict):
        raise ErrorN8N("Respuesta inesperada de n8n")
    return data


def n8n_disponible() -> bool:
    try:
        return requests.get(f"{_base()}/healthz", timeout=2).status_code == 200
    except requests.exceptions.RequestException:
        return False


def validar_reserva(cliente, servicio, barbero, fecha, hora, telefono) -> list[str]:
    errores = []
    for nombre, valor in (("cliente", cliente), ("servicio", servicio), ("barbero", barbero)):
        v = (valor or "").strip()
        if not v:
            errores.append(f"{nombre}: es obligatorio")
        elif len(v) > 80:
            errores.append(f"{nombre}: máximo 80 caracteres")
    if not isinstance(fecha, date):
        errores.append("fecha: no es válida")
    if not RE_HORA.match(hora or ""):
        errores.append("hora: usa el formato HH:MM (24 h)")
    if not RE_TELEFONO.match((telefono or "").strip()):
        errores.append("telefono: usa formato internacional, ej. +51987654321")
    return errores


def reservar(cliente: str, servicio: str, barbero: str, fecha: date, hora: str, telefono: str) -> dict:
    """Workflow 'reservar'. n8n responde 200 siempre; ok=false significa horario ocupado."""
    errores = validar_reserva(cliente, servicio, barbero, fecha, hora, telefono)
    if errores:
        raise ErrorValidacion("; ".join(errores))
    data = llamar_n8n("reservar", {
        "Cliente": cliente.strip(), "Servicio": servicio.strip(), "Barbero": barbero.strip(),
        "Fecha": fecha.isoformat(), "Hora": hora, "Telefono": telefono.strip(),
    })
    if data.get("ok") is False:
        raise HorarioOcupado(data.get("mensaje") or "Horario no disponible")
    if data.get("ok") is not True:
        raise ErrorN8N("Respuesta inesperada del workflow de reservas")
    # ID_Cita solo viene con el workflow parcheado (workflows/balberia_homelo.patched.json)
    return {"mensaje": data.get("mensaje"), "id_cita": data.get("ID_Cita")}


def checkin(id_cita: str) -> dict:
    """Workflow 'checkin'. Si el ID no existe, el workflow no llega a responder ok=true."""
    if not (id_cita or "").strip():
        raise ErrorValidacion("Ingresa el ID de la cita")
    data = llamar_n8n("checkin", {"ID_Cita": id_cita.strip()})
    if data.get("ok") is not True:
        raise CitaNoEncontrada("Cita no encontrada o check-in no registrado")
    return {
        "mensaje": data.get("mensaje"),
        "id_cita": data.get("ID_Cita"),
        "hora_checkin": data.get("Hora_CheckIn"),
        "estado": data.get("Estado"),
    }


def informe(fecha: Optional[date] = None) -> str:
    """Informe diario (Chat Trigger + Ollama). Requiere 'Make Chat Publicly Available' y workflow activo."""
    chat_id = os.getenv("N8N_CHAT_WEBHOOK_ID")
    if not chat_id:
        raise InformeNoConfigurado("Define N8N_CHAT_WEBHOOK_ID en tu .env para usar el informe")
    texto = f"Informe del día {fecha.isoformat()}" if fecha else "Informe de hoy"
    data = llamar_n8n(
        f"{chat_id}/chat",
        {"action": "sendMessage", "sessionId": uuid4().hex, "chatInput": texto},
        timeout=180,  # el modelo local puede tardar
    )
    salida = data.get("output") or data.get("text")
    if not salida:
        raise ErrorN8N("El informe llegó vacío")
    return salida


# =====================================================================
#  Interfaz Streamlit
# =====================================================================
def _mostrar(e: ErrorBarberia):
    if isinstance(e, HorarioOcupado):
        st.warning(str(e))
    elif isinstance(e, InformeNoConfigurado):
        st.info(str(e))
    else:
        st.error(str(e))


def interfaz():
    st.set_page_config(page_title="Barbería", page_icon="💈", layout="centered")

    with st.sidebar:
        st.header("Estado")
        if n8n_disponible():
            st.success("n8n conectado")
        else:
            st.error("n8n no disponible")
        st.caption(f"n8n: {_base()} · modo {os.getenv('N8N_MODE', 'production')}")
        if os.getenv("DEBUG_CONFIG") == "1":  # actívalo con DEBUG_CONFIG = "1" en Secrets / .env
            token = (os.getenv("N8N_TOKEN") or "").strip()
            with st.expander("Diagnóstico"):
                st.write({
                    "cabecera enviada": (os.getenv("N8N_HEADER") or "").strip() or "X-API-Key (por defecto)",
                    "N8N_TOKEN definido": bool(token),
                    "largo del token": len(token),
                    "empieza con": token[:2] if token else "",
                    "termina con": token[-2:] if token else "",
                })

    st.title("💈 Barbería")
    tab_reserva, tab_checkin, tab_informe = st.tabs(["Reservar", "Check-in", "Informe del día"])

    with tab_reserva:
        with st.form("form_reserva"):
            cliente = st.text_input("Cliente", key="cliente")
            c1, c2 = st.columns(2)
            servicio = c1.text_input("Servicio", key="servicio")
            barbero = c2.text_input("Barbero", key="barbero")
            c3, c4 = st.columns(2)
            fecha = c3.date_input("Fecha", min_value=date.today(), key="fecha")
            hora = c4.time_input("Hora", value=time(10, 0), step=900, key="hora")
            telefono = st.text_input("Teléfono", placeholder="+51987654321", key="telefono",
                                     help="Formato internacional, necesario para el SMS de recordatorio")
            enviar = st.form_submit_button("Reservar", type="primary", key="enviar_reserva")

        if enviar:
            try:
                with st.spinner("Registrando reserva…"):
                    res = reservar(cliente, servicio, barbero, fecha, hora.strftime("%H:%M"), telefono)
                st.success(res["mensaje"] or "Reserva registrada")
                if res["id_cita"]:
                    st.session_state["ultimo_id"] = res["id_cita"]
                    st.info(f"ID de la cita: **{res['id_cita']}** (ya está cargado en la pestaña Check-in)")
            except ErrorBarberia as e:
                _mostrar(e)

    with tab_checkin:
        with st.form("form_checkin"):
            id_cita = st.text_input("ID de la cita", value=st.session_state.get("ultimo_id", ""),
                                    placeholder="CIT-1712345678901", key="id_cita")
            marcar = st.form_submit_button("Registrar llegada", type="primary", key="enviar_checkin")

        if marcar:
            try:
                with st.spinner("Registrando check-in…"):
                    res = checkin(id_cita)
                st.success(f"{res['mensaje']} — {res['hora_checkin']} ({res['estado']})")
            except ErrorBarberia as e:
                _mostrar(e)

    with tab_informe:
        st.caption("Lo genera el modelo local de Ollama a partir de la hoja de citas; puede tardar.")
        fecha_informe = st.date_input("Fecha del informe", value=date.today(), key="fecha_informe")
        if st.button("Generar informe", key="generar_informe"):
            try:
                with st.spinner("Generando informe…"):
                    st.markdown(informe(fecha_informe))
            except ErrorBarberia as e:
                _mostrar(e)


if __name__ == "__main__":  # Streamlit ejecuta el script como __main__; pytest lo importa sin dibujar nada
    interfaz()
