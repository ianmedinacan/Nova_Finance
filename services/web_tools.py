"""
services/web_tools.py
---------------------
Herramientas de internet de uso rápido:
  - get_time()      -> hora y fecha actual
  - get_weather()   -> clima de una ciudad (vía wttr.in, SIN clave de API)
"""

import datetime
import urllib.parse

import requests


def get_time() -> str:
    """Devuelve la hora y fecha actual en español, legible para humanos."""
    ahora = datetime.datetime.now()
    dias = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    meses = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
             "agosto", "septiembre", "octubre", "noviembre", "diciembre"]
    dia_semana = dias[ahora.weekday()]
    mes = meses[ahora.month - 1]
    return (f"Son las {ahora.strftime('%H:%M')} del {dia_semana} "
            f"{ahora.day} de {mes} de {ahora.year}.")


def get_weather(city: str) -> str:
    """
    Obtiene el clima de una ciudad usando wttr.in (gratis, sin clave).
    El formato '%C+%t+(%f)+humedad+%h' pide: condición, temperatura,
    sensación térmica y humedad.
    """
    try:
        ciudad = urllib.parse.quote(city)
        url = f"https://wttr.in/{ciudad}?format=%C+%t+sensacion+%f+humedad+%h&lang=es"
        resp = requests.get(url, timeout=10, headers={"User-Agent": "curl/8.0"})
        if resp.status_code == 200 and resp.text.strip():
            return f"El clima en {city}: {resp.text.strip()}."
        return f"No pude obtener el clima de {city} en este momento."
    except Exception as e:
        return f"Error al consultar el clima: {e}"
