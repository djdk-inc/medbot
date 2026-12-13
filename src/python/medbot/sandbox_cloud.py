import hashlib
import re
from typing import Any

from medbot.home import MedbotError

PROJECT = "djdk-inc"
REGION = "us-central1"
NETWORK = "medbot-sandbox"
SUBNETWORK = "medbot-sandbox"
PROXY_NAME = "medbot-sandbox-swp"
PROXY_IP = "10.8.0.2"
PROXY_RANGE = f"{PROXY_IP}/32"
PROXY_PORT = "3128"
IMAGE = f"{REGION}-docker.pkg.dev/{PROJECT}/medbot/sandbox:latest"
TIMEOUT = "300s"
DENY_PRIORITY = 65000
ALLOW_PRIORITY = 1000
SITE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:[0-9]{1,5})?$")


def slug(site: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", site.lower()).strip("-")[:40].strip("-")


def check(site: str) -> str:
    if not SITE.fullmatch(site):
        raise MedbotError(f"sandbox site must be one host or host:port, got {site!r}")
    return site


def render(site: str) -> dict[str, Any]:
    check(site)
    name = f"medbot-sandbox-{slug(site)}-{hashlib.sha256(site.encode()).hexdigest()[:8]}"
    return {
        "project": PROJECT,
        "region": REGION,
        "job": {
            "name": f"projects/{PROJECT}/locations/{REGION}/jobs/{name}",
            "template": {
                "taskCount": 1,
                "template": {
                    "maxRetries": 0,
                    "timeout": TIMEOUT,
                    "containers": [
                        {
                            "image": IMAGE,
                            "env": [
                                {"name": "HTTPS_PROXY", "value": f"http://{PROXY_IP}:{PROXY_PORT}"},
                                {"name": "MEDBOT_SANDBOX_SITE", "value": site},
                            ],
                        }
                    ],
                    "vpcAccess": {
                        "egress": "ALL_TRAFFIC",
                        "networkInterfaces": [{"network": NETWORK, "subnetwork": SUBNETWORK}],
                    },
                    "volumes": [],
                },
            },
        },
        "proxy": {"name": PROXY_NAME, "range": PROXY_RANGE},
        "firewall": [
            {
                "name": "medbot-sandbox-deny-all-egress",
                "network": NETWORK,
                "direction": "EGRESS",
                "priority": DENY_PRIORITY,
                "denied": [{"IPProtocol": "all"}],
                "destinationRanges": ["0.0.0.0/0"],
            },
            {
                "name": "medbot-sandbox-allow-proxy",
                "network": NETWORK,
                "direction": "EGRESS",
                "priority": ALLOW_PRIORITY,
                "allowed": [{"IPProtocol": "tcp", "ports": [PROXY_PORT]}],
                "destinationRanges": [PROXY_RANGE],
            },
        ],
        "egress_allowlist": {"name": name, "hosts": [site]},
    }
