"""The two ways the App Service reaches the container side directly.
(Everything else goes through Postgres: schedules, queued runs, run history.)"""

import httpx

from shared import obs, settings


async def invoke(owner, graph, body, user_token):
    """POST /run/<owner>/<graph> on the runtime API, as the signed-in user:
    their own access token is passed on, so the Container App authenticates them, not us."""
    headers = {"Authorization": f"Bearer {user_token}"} if user_token else {}
    async with httpx.AsyncClient(timeout=180) as client:
        response = await client.post(f"{settings.RUNTIME_API_URL}/run/{owner}/{graph}", json=body, headers=headers)
    try:
        return response.status_code, response.json()
    except ValueError:  # e.g. the platform's own 401/503 page
        return response.status_code, {"detail": response.text[:300]}


def start_batch_job():
    """Wake the Container Apps job now instead of waiting for its next timer tick.
    Returns True when the job was started. A queued run is safe either way: the
    job's own timer picks it up within a few minutes."""
    if settings.IS_LOCAL:
        return False  # locally you start it yourself: python -m container.batch
    from azure.identity import ManagedIdentityCredential

    try:
        token = ManagedIdentityCredential(client_id=settings.WORKLOAD_CLIENT_ID).get_token(
            "https://management.azure.com/.default").token
        response = httpx.post(
            f"https://management.azure.com{settings.BATCH_JOB_RESOURCE_ID}/start",
            params={"api-version": "2024-03-01"}, headers={"Authorization": f"Bearer {token}"}, timeout=30,
        )
        response.raise_for_status()
    except Exception as err:
        obs.error("JOB.start", err, job=settings.BATCH_JOB_RESOURCE_ID.rsplit("/", 1)[-1],
                  body=getattr(getattr(err, "response", None), "text", None))
        return False
    obs.event("JOB.start", job=settings.BATCH_JOB_RESOURCE_ID.rsplit("/", 1)[-1], execution=response.json().get("name"))
    return True
