"""Check authenticated read access to the T-Invest sandbox without modifying any account."""

import http.client
import json
import os
import ssl
import time
from pathlib import Path
from typing import NoReturn

SANDBOX_HOST = "sandbox-invest-public-api.tbank.ru"
ACCOUNTS_PATH = "/rest/tinkoff.public.invest.api.contract.v1.UsersService/GetAccounts"
ROOT_CA = Path(__file__).resolve().parents[2] / "tksbrokerapi/certs/russian-trusted-root-ca.pem"
UNEXPECTED = "GetAccounts returned an unexpected response shape."


def _Unique(fields: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate wire fields before an earlier account or error can be overwritten."""

    record = dict(fields)

    if len(record) != len(fields):
        raise SystemExit(UNEXPECTED)

    return record


def _RejectConstant(value: str) -> NoReturn:
    """Disallow the non-standard NaN and infinity literals accepted by Python's JSON decoder."""

    raise ValueError("Invalid JSON number")


def _CheckInventory(response: http.client.HTTPResponse) -> None:
    """Accept an empty sandbox, but reject partial pages, errors and ambiguous account IDs."""

    if response.getheader("Content-Range") is not None:
        raise SystemExit(UNEXPECTED)

    try:
        data = json.loads(response.read(), object_pairs_hook=_Unique, parse_constant=_RejectConstant)

    except (ValueError, RecursionError):
        raise SystemExit("GetAccounts returned invalid JSON.") from None

    if (
        not isinstance(data, dict) or "error" in data or "code" in data
        or data.get("hasNext", False) is not False or data.get("nextPageToken", "") != ""
        or data.get("nextCursor", "") != "" or not isinstance(data.get("accounts"), list)
    ):
        raise SystemExit(UNEXPECTED)

    seen = set()

    for row in data["accounts"]:
        if not isinstance(row, dict) or "error" in row or "code" in row:
            raise SystemExit(UNEXPECTED)

        account = row.get("id")

        if not isinstance(account, str) or not account or account.strip() != account or account in seen:
            raise SystemExit(UNEXPECTED)

        seen.add(account)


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
                _CheckInventory(response)

                return

            reason = f"HTTP {response.status}"

            if response.status not in (408, 429, 500, 502, 503, 504):
                raise SystemExit(f"GetAccounts failed: {reason}.")

        except ValueError:
            raise SystemExit("Invalid sandbox request.") from None

        except ssl.SSLError:
            raise SystemExit("GetAccounts TLS validation or handshake failed.") from None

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
