"""Gestión de tokens personales del MCP. Se ejecuta dentro del contenedor de la app:

    docker compose exec app python -m scripts.mcp_tokens add <etiqueta>    # imprime el token una sola vez
    docker compose exec app python -m scripts.mcp_tokens list
    docker compose exec app python -m scripts.mcp_tokens revoke <id>

La etiqueta identifica a la persona en la auditoría (`mcp:<etiqueta>`): usa algo como su nombre de usuario.
"""
import re, sys

from hub.db import pool
from hub.identity import digest_of, new_token


def main(argv):
    cmd = argv[0] if argv else ""
    with pool.connection() as c:
        if cmd == "add" and len(argv) == 2:
            if not re.fullmatch(r"[a-z0-9._-]{2,60}", argv[1]):
                sys.exit("Etiqueta no válida (minúsculas, números, . _ -)")
            token = new_token()
            row = c.execute("INSERT INTO mcp_tokens(label,token_hash) VALUES(%s,%s) RETURNING id", (argv[1], digest_of(token))).fetchone()
            print(f"Token {row[0]} emitido para mcp:{argv[1]}. Guárdalo ahora: no se puede volver a ver.", file=sys.stderr)
            print(token)
        elif cmd == "list":
            for r in c.execute("SELECT id,label,created_at,last_used_at,revoked_at FROM mcp_tokens ORDER BY id"):
                print(r[0], r[1], "creado", r[2].date(), "último uso", r[3] or "-", "REVOCADO" if r[4] else "")
        elif cmd == "revoke" and len(argv) == 2:
            n = c.execute("UPDATE mcp_tokens SET revoked_at=now() WHERE id=%s AND revoked_at IS NULL", (int(argv[1]),)).rowcount
            print("Token revocado (surte efecto en menos de 1 minuto)" if n else "No existe o ya estaba revocado")
        else:
            sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
