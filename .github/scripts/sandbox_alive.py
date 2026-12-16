"""Check authenticated read access to the T-Invest sandbox without modifying any account."""

import http.client
import json
import os
from pathlib import Path
import ssl
import time


SANDBOX_HOST = "sandbox-invest-public-api.tbank.ru"
ACCOUNTS_PATH = "/rest/tinkoff.public.invest.api.contract.v1.UsersService/GetAccounts"
ROOT_CA = Path(__file__).resolve().parents[2] / "tksbrokerapi/certs/russian-trusted-root-ca.pem"


def CheckAccounts(token: str) -> None:
    """Require a valid GetAccounts response and retry temporary transport or broker failures."""

    # http.client can include the entire Authorization value in a header error.
    if not token or not token.isascii() or not token.isprintable() or " " in token:
        raise SystemExit("Invalid sandbox token format.")

    context = ssl.create_default_context()
    context.load_verify_locations(cafile=str(ROOT_CA))
    for attempt in range(3):
        connection = http.client.HTTPSConnection(SANDBOX_HOST, timeout=15, context=context)
        try:
            connection.request(
                "POST", ACCOUNTS_PATH, body=b"{}",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            )
            response = connection.getresponse()
            if response.status == 200:
                try:
                    data = json.loads(response.read())
                except (UnicodeError, json.JSONDecodeError):
                    raise SystemExit("GetAccounts returned invalid JSON.")
                if not isinstance(data, dict) or not isinstance(data.get("accounts"), list):
                    raise SystemExit("GetAccounts returned an unexpected response shape.")
                return
            reason = f"HTTP {response.status}"
            if response.status not in (408, 429, 500, 502, 503, 504):
                raise SystemExit(f"GetAccounts failed: {reason}.")
        except ValueError:
            raise SystemExit("Invalid sandbox request.") from None
        except ssl.SSLError:
            raise SystemExit("GetAccounts TLS validation or handshake failed.")
        except (OSError, http.client.HTTPException):
            reason = "transport error"
        finally:
            connection.close()
        if attempt < 2:
            time.sleep(2 ** attempt)
    raise SystemExit(f"GetAccounts failed after 3 attempts: {reason}.")


if __name__ == "__main__":
    token = os.environ.get("TKS_SANDBOX_TOKEN")
    if not token:
        raise SystemExit("The sandbox token is missing.")
    CheckAccounts(token)
    print("Sandbox GetAccounts succeeded.")
