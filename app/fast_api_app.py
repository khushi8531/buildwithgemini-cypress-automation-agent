# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     https://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

import contextlib
import os
from collections.abc import AsyncIterator

import google.auth
from a2a.server.tasks import InMemoryTaskStore
from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from google.adk.cli.fast_api import get_fast_api_app
from google.adk.runners import Runner
from google.cloud import logging as google_cloud_logging

from app.app_utils import services
from app.app_utils.a2a import attach_a2a_routes
from app.app_utils.typing import Feedback

load_dotenv()
_, project_id = google.auth.default()
logging_client = google_cloud_logging.Client()
logger = logging_client.logger(__name__)
allow_origins = (
    os.getenv("ALLOW_ORIGINS", "").split(",") if os.getenv("ALLOW_ORIGINS") else None
)

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    from app.agent import app as adk_app
    from app.agent import root_agent

    runner = Runner(
        app=adk_app,
        session_service=services.get_session_service(),
        artifact_service=services.get_artifact_service(),
        auto_create_session=True,
    )
    app.state.runner = runner
    app.state.agent_app_name = adk_app.name
    await attach_a2a_routes(
        app,
        agent=root_agent,
        runner=runner,
        task_store=InMemoryTaskStore(),
        rpc_path=f"/a2a/{adk_app.name}",
    )
    yield


app: FastAPI = get_fast_api_app(
    agents_dir=AGENT_DIR,
    web=True,
    artifact_service_uri=services.ARTIFACT_SERVICE_URI,
    allow_origins=allow_origins,
    session_service_uri=services.SESSION_SERVICE_URI,
    otel_to_cloud=True,
    lifespan=lifespan,
)
app.title = "cypress-automation-agent"
app.description = "API for interacting with the Agent cypress-automation-agent"

static_dir = os.path.join(AGENT_DIR, "app", "static")
if os.path.exists(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")


@app.get("/cypress-portal", response_class=HTMLResponse)
async def get_cypress_portal():
    """Serves the interactive Cypress E2E Automation Code Generator UI."""
    html_path = os.path.join(AGENT_DIR, "app", "static", "ui.html")
    if os.path.exists(html_path):
        with open(html_path, "r") as f:
            return HTMLResponse(content=f.read())
    return HTMLResponse("<h1>Cypress UI portal file not found</h1>")


@app.post("/generate-cypress")
async def generate_cypress_endpoint(request: Request):
    """Endpoint handling UI inputs and executing agent pipeline to generate Cypress .cy.js spec."""
    body = await request.json()
    jira_key = body.get("jira_key", "")
    figma_key = body.get("figma_key", "")
    figma_nodes = body.get("figma_nodes", "")
    spec_name = body.get("spec_name", "Checkout Feature")

    prompt = f"""Use fetch_jira_requirements and fetch_figma_selectors to retrieve data, then call format_cypress_spec to generate Cypress E2E test script (.cy.js) for feature '{spec_name}'.
Inputs:
- Jira Story Key: {jira_key or 'PROJ-101'}
- Figma File Key: {figma_key or 'sample'}
- Figma Node IDs: {figma_nodes or '1:2'}

Output the full Cypress JavaScript test spec code."""

    runner = request.app.state.runner
    response_text = ""
    async for event in runner.run_async(
        user_id="ui_user",
        session_id="ui_session",
        new_message={"role": "user", "parts": [{"text": prompt}]},
    ):
        if hasattr(event, "content") and event.content:
            for part in event.content.parts:
                if hasattr(part, "text") and part.text:
                    response_text += part.text

    return JSONResponse({"status": "success", "code": response_text})


@app.post("/feedback")
def collect_feedback(feedback: Feedback) -> dict[str, str]:
    logger.log_struct(feedback.model_dump(), severity="INFO")
    return {"status": "success"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8001)
