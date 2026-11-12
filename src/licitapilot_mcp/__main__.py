"""Punto de entrada: `licitapilot-mcp` (stdio) o `licitapilot-mcp --http` (servidor remoto)."""
from __future__ import annotations

import argparse
import logging
import os

from mcp.server.transport_security import TransportSecuritySettings

from .server import mcp


def main() -> None:
    parser = argparse.ArgumentParser(prog="licitapilot-mcp", description="Servidor MCP de LicitaPilot")
    parser.add_argument("--http", action="store_true", help="Sirve por Streamable HTTP en lugar de stdio")
    parser.add_argument("--host", default=os.environ.get("MCP_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("MCP_PORT", "8000")))
    parser.add_argument("--path", default=os.environ.get("MCP_PATH", "/mcp"))
    args = parser.parse_args()
    # httpx registra cada petición en INFO; en stdio solo ensucia los logs del cliente.
    logging.getLogger("httpx").setLevel(logging.WARNING)

    if not args.http:
        mcp.run()
        return

    # Hosts admitidos (protección DNS rebinding). Detrás de un proxy, añade tu dominio en
    # MCP_ALLOWED_HOSTS, separado por comas.
    hosts = [h.strip() for h in os.environ.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=bool(hosts),
        allowed_hosts=hosts + ["127.0.0.1:*", "localhost:*"],
    )
    mcp.run(
        "streamable-http",
        host=args.host,
        port=args.port,
        streamable_http_path=args.path,
        stateless_http=True,
        json_response=True,
        transport_security=security,
    )


if __name__ == "__main__":
    main()
