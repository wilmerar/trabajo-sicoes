#!/usr/bin/env python3
"""
Buscador de convocatorias nacionales SICOES (Bolivia).

Usa la API interna del portal (misma que el buscador web):
  POST /portal/contrataciones/operacion.php

Ejemplos:
  python buscar_convocatorias.py --objeto software --estado vigente
  python buscar_convocatorias.py --objeto "equipo informático" --departamento "La Paz" --tipo Bienes
  python buscar_convocatorias.py --cuce 26-0046-38 --max-paginas 5 --salida resultados.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import requests

BASE_URL = "https://www.sicoes.gob.bo"
INDEX_URL = f"{BASE_URL}/portal/index.php"
CONV_URL = f"{BASE_URL}/portal/contrataciones/busqueda/convocatorias.php"
API_URL = f"{BASE_URL}/portal/contrataciones/operacion.php"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

COLUMNAS_SIMPLE = [
    "cuce",
    "entidad",
    "tipo_contratacion",
    "modalidad",
    "objeto",
    "subasta",
    "fecha_publicacion",
    "fecha_presentacion",
    "estado",
    "archivos",
    "formularios",
    "reportes",
]

COLUMNAS_AVANZADA = [
    "cuce",
    "entidad",
    "tipo_contratacion",
    "modalidad",
    "objeto",
    "subasta",
    "fecha_publicacion",
    "fecha_presentacion",
    "estado",
    "archivos",
    "formularios",
    "ficha_proceso",
    "persona_contacto",
    "garantia",
    "costo_pliego",
    "arpc",
    "reunion_aclaracion",
    "fecha_adjudicacion_desierta",
    "departamento",
    "normativa",
]

DEPARTAMENTOS = {
    "chuquisaca": "01",
    "la paz": "02",
    "cochabamba": "03",
    "oruro": "04",
    "potosi": "05",
    "potosí": "05",
    "tarija": "06",
    "santa cruz": "07",
    "beni": "08",
    "pando": "09",
    "no aplica": "NA",
}

TIPOS = {
    "bienes": "B",
    "obras": "O",
    "servicios": "S",
    "servicios generales": "S",
    "consultoria": "C",
    "consultoría": "C",
}

# Códigos de estado más usados (select r1 del buscador avanzado)
ESTADOS = {
    "vigente": "11",
    "en curso": "1C",
    "adjudicado": "1D",
    "contratado": "2C",
    "desierto": "2D",
    "anulado": "1A",
    "suspendido": "1S",
    "cancelado": "2X",
}


def strip_html(value: Any) -> str:
    if value is None:
        return ""
    text = str(value)
    if "%" in text and re.search(r"%[0-9A-Fa-f]{2}", text):
        try:
            text = unquote(text)
        except Exception:
            pass
    text = unescape(text)
    text = re.sub(r"<br\s*/?>", " | ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def extract_href(value: Any) -> str:
    if value is None:
        return ""
    text = str(value)
    if "%" in text and re.search(r"%[0-9A-Fa-f]{2}", text):
        try:
            text = unquote(text)
        except Exception:
            pass
    m = re.search(r"irFicha\('([^']+)'\)", text)
    if m:
        return BASE_URL + m.group(1)
    m = re.search(r"href=['\"]([^'\"]+)['\"]", text)
    if m and m.group(1) != "#":
        href = m.group(1)
        if href.startswith("/"):
            return BASE_URL + href
        return href
    return strip_html(text)


class SicoesClient:
    def __init__(self, delay: float = 1.5, timeout: int = 60) -> None:
        self.delay = delay
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": USER_AGENT,
                "Accept": "application/json, text/javascript, */*; q=0.01",
                "X-Requested-With": "XMLHttpRequest",
            }
        )
        self.timeout = timeout
        self.token = ""
        self.cols_simple: list[str] = []
        self.cols_avanzada: list[str] = []

    def iniciar_sesion(self) -> None:
        r = self.session.get(INDEX_URL, timeout=self.timeout)
        r.raise_for_status()
        token = self._extraer_token(r.text)
        if not token:
            raise RuntimeError("No se pudo obtener el token inicial de SICOES.")

        r = self.session.get(
            CONV_URL,
            params={"tipo": "convNacional", "token": token},
            headers={"Referer": INDEX_URL},
            timeout=self.timeout,
        )
        r.raise_for_status()
        if "formSimple" not in r.text and "formAvanzada" not in r.text:
            raise RuntimeError(
                "No se cargó el buscador de convocatorias. "
                "El token o la sesión pueden haber caducado; reintenta."
            )

        self.token = self._extraer_token(r.text) or token
        self.cols_simple = self._extraer_cols(r.text, "colsConvocatoriasSimple")
        self.cols_avanzada = self._extraer_cols(r.text, "colsConvocatoriasAvanzada")
        if not self.cols_simple:
            raise RuntimeError("No se encontraron las claves de columnas (Simple).")

    @staticmethod
    def _extraer_token(html: str) -> str:
        m = re.search(
            r'id=["\']token["\'][^>]*value=["\']([^"\']+)["\']',
            html,
            flags=re.I,
        )
        if m:
            return m.group(1)
        m = re.search(r'name=["\']token["\']\s+value=["\']([^"\']+)["\']', html, flags=re.I)
        return m.group(1) if m else ""

    @staticmethod
    def _extraer_cols(html: str, field_id: str) -> list[str]:
        m = re.search(
            rf'id=["\']{re.escape(field_id)}["\'][^>]*value=[\'"](\[[^\]]+\])[\'"]',
            html,
            flags=re.I,
        )
        if not m:
            return []
        return json.loads(m.group(1))

    def buscar(
        self,
        *,
        objeto: str = "",
        entidad: str = "",
        cuce: str = "",
        departamento: str = "",
        tipo: str = "",
        estado: str = "vigente",
        modalidad: str = "",
        publicacion_desde: str = "",
        publicacion_hasta: str = "",
        presentacion_desde: str = "",
        presentacion_hasta: str = "",
        subasta: str = "",
        page_size: int = 10,
        max_paginas: int | None = None,
        usar_avanzada: bool = True,
    ) -> list[dict[str, str]]:
        if not self.token:
            self.iniciar_sesion()

        payload = self._armar_payload(
            objeto=objeto,
            entidad=entidad,
            cuce=cuce,
            departamento=departamento,
            tipo=tipo,
            estado=estado,
            modalidad=modalidad,
            publicacion_desde=publicacion_desde,
            publicacion_hasta=publicacion_hasta,
            presentacion_desde=presentacion_desde,
            presentacion_hasta=presentacion_hasta,
            subasta=subasta,
            usar_avanzada=usar_avanzada,
        )

        resultados: list[dict[str, str]] = []
        pagina = 1
        total = None
        col_keys: list[str] | None = None
        col_names: list[str] | None = None

        while True:
            if max_paginas is not None and pagina > max_paginas:
                break

            body = dict(payload)
            body.update(
                {
                    "operacion": "convNacional",
                    "draw": str(pagina),
                    "start": str((pagina - 1) * page_size),
                    "length": str(page_size),
                    "captcha": "",
                }
            )

            r = self.session.post(
                API_URL,
                data=body,
                headers={"Referer": f"{CONV_URL}?tipo=convNacional"},
                timeout=self.timeout,
            )
            if r.status_code != 200:
                raise RuntimeError(f"Error HTTP {r.status_code} al consultar SICOES.")

            try:
                data = r.json()
            except json.JSONDecodeError as exc:
                raise RuntimeError(
                    "Respuesta no JSON (posible sesión expirada o bloqueo). "
                    "Vuelve a ejecutar el script."
                ) from exc

            if data.get("codigoError") == 1:
                raise RuntimeError(
                    "SICOES pide al menos un criterio de búsqueda. "
                    "Indica --objeto, --entidad, --cuce u otro filtro."
                )

            rows = data.get("data") or []
            if isinstance(rows, dict):
                rows = list(rows.values())

            if total is None:
                total = int(data.get("recordsTotal") or 0)
                print(f"Total estimado: {total} registro(s)", file=sys.stderr)

            if not rows:
                break

            if col_keys is None:
                col_keys, col_names = self._resolver_columnas(rows[0], usar_avanzada)

            for row in rows:
                resultados.append(self._mapear_fila(row, col_keys, col_names))

            print(
                f"Página {pagina}: +{len(rows)} (acumulado {len(resultados)})",
                file=sys.stderr,
            )

            if len(resultados) >= total:
                break
            if len(rows) < page_size:
                break

            pagina += 1
            time.sleep(self.delay)

        return resultados

    def _resolver_columnas(
        self, sample_row: dict[str, Any], prefer_avanzada: bool
    ) -> tuple[list[str], list[str]]:
        keys = list(sample_row.keys())
        set_keys = set(keys)

        if self.cols_avanzada and set_keys == set(self.cols_avanzada):
            return self.cols_avanzada, COLUMNAS_AVANZADA[: len(self.cols_avanzada)]

        if self.cols_simple and set_keys == set(self.cols_simple):
            return self.cols_simple, COLUMNAS_SIMPLE[: len(self.cols_simple)]

        # Fallback: mapear por orden de aparición en el JSON
        names = (
            COLUMNAS_AVANZADA
            if (prefer_avanzada and len(keys) >= 15) or len(keys) >= 15
            else COLUMNAS_SIMPLE
        )
        n = min(len(keys), len(names))
        print(
            f"Aviso: mapeo por orden ({n} columnas); claves ofuscadas no coinciden.",
            file=sys.stderr,
        )
        return keys[:n], names[:n]

    def _mapear_fila(
        self, row: dict[str, Any], col_keys: list[str], col_names: list[str]
    ) -> dict[str, str]:
        item: dict[str, str] = {}
        for key, name in zip(col_keys, col_names):
            raw = row.get(key, "")
            if name in {"ficha_proceso", "reportes"}:
                item[name] = extract_href(raw) if name == "ficha_proceso" else strip_html(raw)
                if name == "reportes":
                    item["ficha_proceso"] = extract_href(raw)
            elif name in {"archivos", "formularios"}:
                item[name] = strip_html(raw)
            else:
                item[name] = strip_html(raw)

        if item.get("cuce") and not item.get("ficha_proceso"):
            item["ficha_proceso"] = (
                f"{BASE_URL}/portal/contrataciones/ficha/fichaProceso.php"
                f"?cp={item['cuce']}&token={self.token}"
            )
        return item

    def _armar_payload(
        self,
        *,
        objeto: str,
        entidad: str,
        cuce: str,
        departamento: str,
        tipo: str,
        estado: str,
        modalidad: str,
        publicacion_desde: str,
        publicacion_hasta: str,
        presentacion_desde: str,
        presentacion_hasta: str,
        subasta: str,
        usar_avanzada: bool,
    ) -> dict[str, str]:
        payload: dict[str, str] = {
            "token": self.token,
            "entidad": entidad.strip(),
            "objetoContrato": objeto.strip(),
            "publicacionDesde": publicacion_desde.strip(),
            "publicacionHasta": publicacion_hasta.strip(),
            "presentacionPropuestasDesde": presentacion_desde.strip(),
            "presentacionPropuestasHasta": presentacion_hasta.strip(),
            "subasta": subasta.strip(),
        }

        # Tipos (checkboxes del formulario avanzado / simple)
        tipo_code = TIPOS.get(tipo.strip().lower(), tipo.strip().upper())
        if tipo_code in {"B", "O", "S", "C"}:
            mapa = {"B": "bienes", "O": "obras", "S": "servicios", "C": "consultoria"}
            payload[mapa[tipo_code]] = tipo_code
        else:
            payload.update({"bienes": "B", "obras": "O", "servicios": "S", "consultoria": "C"})

        # Estado
        estado_key = estado.strip().lower()
        if estado_key in {"", "todos", "all"}:
            payload["r1"] = ""
        else:
            payload["r1"] = ESTADOS.get(estado_key, estado.strip())

        if not usar_avanzada:
            return payload

        # CUCE partido en 6 campos (ej. 26-0046-38-1660991-1-1)
        partes = [p for p in re.split(r"[-\s]+", cuce.strip()) if p]
        for i in range(6):
            payload[f"cuce{i + 1}"] = partes[i] if i < len(partes) else ""

        dep = departamento.strip().lower()
        payload["codigoDpto"] = DEPARTAMENTOS.get(dep, departamento.strip())

        if modalidad.strip():
            payload["codigoModalidad"] = modalidad.strip().upper()
        else:
            payload["codigoModalidad"] = ""

        if tipo_code in {"B", "O", "S", "C"}:
            payload["codigoContrato"] = tipo_code
        else:
            payload["codigoContrato"] = ""

        # Columnas adicionales del avanzado (activar despliegue)
        for extra in (
            "personaContDespliegue",
            "nomtoGarDespliegue",
            "costoPlieDespliegue",
            "arpcDespliegue",
            "fechaReunionDespliegue",
            "fechaAdjudicacionDespliegue",
            "dptoDespliegue",
            "normativaDespliegue",
        ):
            payload[extra] = "on"

        return payload


def guardar_csv(rows: list[dict[str, str]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fieldnames = list(rows[0].keys())
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Busca convocatorias nacionales en SICOES y exporta CSV.",
    )
    p.add_argument("--objeto", default="", help="Texto del objeto de contratación")
    p.add_argument("--entidad", default="", help="Nombre de la entidad convocante")
    p.add_argument("--cuce", default="", help="CUCE completo o parcial (ej. 26-0046)")
    p.add_argument(
        "--departamento",
        default="",
        help="La Paz, Santa Cruz, Cochabamba, ...",
    )
    p.add_argument(
        "--tipo",
        default="",
        help="Bienes | Obras | Servicios | Consultoria (vacío = todos)",
    )
    p.add_argument(
        "--estado",
        default="vigente",
        help="vigente | en curso | adjudicado | contratado | desierto | todos",
    )
    p.add_argument("--modalidad", default="", help="CM, LP, ANPE, ANPP, EX, CD, ...")
    p.add_argument("--pub-desde", default="", dest="pub_desde", help="dd/mm/aaaa")
    p.add_argument("--pub-hasta", default="", dest="pub_hasta", help="dd/mm/aaaa")
    p.add_argument("--pres-desde", default="", dest="pres_desde", help="dd/mm/aaaa")
    p.add_argument("--pres-hasta", default="", dest="pres_hasta", help="dd/mm/aaaa")
    p.add_argument(
        "--subasta",
        default="",
        choices=["", "S", "N"],
        help="S = solo subasta, N = sin subasta, vacío = todas",
    )
    p.add_argument(
        "--simple",
        action="store_true",
        help="Usar búsqueda simple (menos columnas)",
    )
    p.add_argument("--max-paginas", type=int, default=None, help="Límite de páginas")
    p.add_argument("--page-size", type=int, default=10, help="Registros por página (default 10)")
    p.add_argument("--delay", type=float, default=1.5, help="Segundos entre páginas")
    p.add_argument(
        "--salida",
        default="output/convocatorias.csv",
        help="Ruta del CSV de salida",
    )
    return p


def main() -> int:
    args = build_parser().parse_args()

    if not any([args.objeto, args.entidad, args.cuce, args.pub_desde, args.pres_desde]):
        print(
            "Indica al menos un criterio: --objeto, --entidad, --cuce o fechas.",
            file=sys.stderr,
        )
        return 2

    client = SicoesClient(delay=args.delay)
    print("Iniciando sesión en SICOES...", file=sys.stderr)
    client.iniciar_sesion()

    rows = client.buscar(
        objeto=args.objeto,
        entidad=args.entidad,
        cuce=args.cuce,
        departamento=args.departamento,
        tipo=args.tipo,
        estado=args.estado,
        modalidad=args.modalidad,
        publicacion_desde=args.pub_desde,
        publicacion_hasta=args.pub_hasta,
        presentacion_desde=args.pres_desde,
        presentacion_hasta=args.pres_hasta,
        subasta=args.subasta,
        page_size=args.page_size,
        max_paginas=args.max_paginas,
        usar_avanzada=not args.simple,
    )

    salida = Path(args.salida)
    guardar_csv(rows, salida)
    print(f"Guardado: {salida.resolve()} ({len(rows)} filas)", file=sys.stderr)

    # Vista previa en consola
    for row in rows[:5]:
        print(
            f"- {row.get('cuce', '')} | {row.get('estado', '')} | "
            f"{row.get('objeto', '')[:80]}"
        )
    if len(rows) > 5:
        print(f"... y {len(rows) - 5} más")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
