"""The Kubernetes API with the pod's own ServiceAccount."""

import ssl
from pathlib import Path

from services.common.http import HttpSource

CREDENTIALS = Path("/var/run/secrets/kubernetes.io/serviceaccount")


def kubernetes_api(url: str) -> HttpSource:
    """The API; outside a cluster without credentials, for example through `kubectl proxy`."""
    if not CREDENTIALS.exists():
        return HttpSource("Kubernetes", url)
    trust = ssl.create_default_context(cafile=str(CREDENTIALS / "ca.crt"))
    return HttpSource("Kubernetes", url, verify=trust, headers=_token)


def _token() -> dict[str, str]:
    """The pod's token. Kubernetes renews the file about every hour."""
    return {"Authorization": f"Bearer {(CREDENTIALS / 'token').read_text()}"}
