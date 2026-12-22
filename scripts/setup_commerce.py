"""Create independent sandbox secrets without touching the application's .env."""

import secrets
from pathlib import Path

root = Path(__file__).resolve().parents[1]
target = root / ".env.commerce"
if not target.exists():
    target.write_text(
        "COMMERCE_DB_PASSWORD="
        + secrets.token_hex(24)
        + "\nCOMMERCE_BRIDGE_TOKEN="
        + secrets.token_hex(32)
        + "\n",
        encoding="utf-8",
    )
values = dict(line.split("=", 1) for line in target.read_text(encoding="utf-8").splitlines() if "=" in line)
(root / "integrations/medusa/.env").write_text(
    "DATABASE_URL=postgres://aftercare:"
    + values["COMMERCE_DB_PASSWORD"]
    + "@localhost:55432/medusa\n"
    + "\n".join(
        name + "=" + values["COMMERCE_BRIDGE_TOKEN"]
        for name in ("JWT_SECRET", "COOKIE_SECRET", "COMMERCE_BRIDGE_TOKEN")
    )
    + "\nPORT="
    + str(int(values.get("COMMERCE_PORT", "9000")))
    + "\nSTORE_CORS=http://localhost:8765\nADMIN_CORS=http://localhost:8765\nAUTH_CORS=http://localhost:8765\n",
    encoding="utf-8",
)
print("Independent commerce credentials ready; application .env unchanged.")
