import json
from pathlib import Path
from typing import Any, cast

from medbot import readonly
from medbot.home import config

SCHEDULER_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
JOB_ENV = {"MEDBOT_HOME": "/tmp/medbot", "MEDBOT_GOOGLE_AUTH": "metadata"}


def settings() -> dict[str, str]:
    table = cast(dict[str, Any], config()["history_sync"])
    return {key: str(value) for key, value in table.items()}


def job_resource(s: dict[str, str]) -> dict[str, Any]:
    container = {
        "image": s["image"],
        "args": ["history", "sync"],
        "env": [{"name": name, "value": value} for name, value in JOB_ENV.items()],
    }
    return {
        "apiVersion": "run.googleapis.com/v1",
        "kind": "Job",
        "metadata": {"name": s["job"], "labels": {"cloud.googleapis.com/location": s["region"]}},
        "spec": {
            "template": {
                "spec": {
                    "template": {
                        "spec": {
                            "serviceAccountName": s["service_account"],
                            "containers": [container],
                        }
                    }
                }
            }
        },
    }


def scheduler_name(s: dict[str, str]) -> str:
    return f"{s['job']}-schedule"


def scheduler_resource(s: dict[str, str]) -> dict[str, Any]:
    project, region, job = s["project"], s["region"], s["job"]
    return {
        "name": f"projects/{project}/locations/{region}/jobs/{scheduler_name(s)}",
        "schedule": s["schedule"],
        "timeZone": s["time_zone"],
        "httpTarget": {
            "uri": f"https://run.googleapis.com/v2/projects/{project}/locations/{region}/jobs/{job}:run",
            "httpMethod": "POST",
            "oauthToken": {"serviceAccountEmail": s["service_account"], "scope": SCHEDULER_SCOPE},
        },
    }


def deploy_commands(s: dict[str, str], job_path: Path) -> list[str]:
    target = scheduler_resource(s)["httpTarget"]
    run = f"gcloud run jobs replace {job_path} --project {s['project']} --region {s['region']}"
    scheduler = (
        f"gcloud scheduler jobs create http {scheduler_name(s)} --project {s['project']} --location {s['region']}"
        f" --schedule '{s['schedule']}' --time-zone {s['time_zone']} --uri {target['uri']} --http-method POST"
        f" --oauth-service-account-email {s['service_account']} --oauth-token-scope {SCHEDULER_SCOPE}"
    )
    return [run, scheduler]


def write_json(path: Path, data: dict[str, Any]) -> None:
    if not readonly.allow("write", str(path)):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def render(out: Path) -> tuple[Path, Path, list[str]]:
    s = settings()
    job_path = out / "job.json"
    scheduler_path = out / "scheduler.json"
    write_json(job_path, job_resource(s))
    write_json(scheduler_path, scheduler_resource(s))
    return job_path, scheduler_path, deploy_commands(s, job_path)
