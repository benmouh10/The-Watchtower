"""Sprint 2 #22: the public reading surface must declare its response schema.

Binary audio streams and the free-form LLM fact-check payload stay untyped on
purpose; everything else a reader or editor calls is checked against a Pydantic
model so OpenAPI documents the real contract.
"""
from app.main import app


def test_event_article_and_health_routes_declare_response_models():
    untyped = []
    for route in app.routes:
        path = getattr(route, "path", "")
        if path == "/favicon.ico":
            continue
        in_scope = (
            path in {"/", "/health"}
            or path.startswith("/api/v1/events")
            or path.startswith("/api/v1/articles")
        )
        if not in_scope:
            continue
        if path.endswith("/audio") or path.endswith("/fact-check"):
            continue  # binary stream / free-form model output
        if getattr(route, "status_code", None) == 204:
            continue  # no response body to type
        if getattr(route, "response_model", None) is None:
            untyped.append((sorted(getattr(route, "methods", ()) or ()), path))
    assert not untyped, f"routes without response_model: {untyped}"


def test_response_models_filter_the_openapi_schema():
    schema = app.openapi()
    health = schema["paths"]["/health"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]
    assert health["$ref"].endswith("HealthResponse")
    assert "model_loaded" in schema["components"]["schemas"]["HealthResponse"]["properties"]
