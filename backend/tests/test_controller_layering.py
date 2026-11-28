"""Layering contract for Sprint 1 issue #4.

A controller may validate input, call a service and shape a response. It must
not own SQL, transactions or provider orchestration: those belong in
``app.services`` and are covered by the service-level tests.
"""
import re
from pathlib import Path

import pytest

CONTROLLERS = Path(__file__).resolve().parents[1] / "app" / "controllers"

FORBIDDEN_SESSION_CALLS = (
    ".execute(",
    ".scalar(",
    "db.get(",
    "db.add(",
    "db.delete(",
    "db.commit(",
    "db.refresh(",
    "db.flush(",
)

PROVIDER_CONSTRUCTION = re.compile(
    r"\b(?:LLM|Scraper|Embedding|Clustering|Illustration|Search)Service\s*\("
)


@pytest.mark.parametrize(
    "path", sorted(CONTROLLERS.glob("*.py")), ids=lambda p: p.name
)
def test_controllers_never_touch_the_session(path):
    source = path.read_text(encoding="utf-8")
    offenders = [token for token in FORBIDDEN_SESSION_CALLS if token in source]
    assert not offenders, f"{path.name} still owns persistence: {offenders}"


@pytest.mark.parametrize(
    "path", sorted(CONTROLLERS.glob("*.py")), ids=lambda p: p.name
)
def test_controllers_never_construct_domain_providers(path):
    source = path.read_text(encoding="utf-8")
    match = PROVIDER_CONSTRUCTION.search(source)
    assert match is None, f"{path.name} constructs {match.group(0) if match else ''}"


def test_expected_service_modules_exist():
    services = CONTROLLERS.parent / "services"
    for name in (
        "admin_service.py",
        "article_service.py",
        "auth_service.py",
        "chatbot_service.py",
        "comment_service.py",
        "event_service.py",
        "fact_check_service.py",
        "newsletter_service.py",
        "push_service.py",
        "reading_list_service.py",
        "topic_trends_service.py",
        "user_service.py",
    ):
        assert (services / name).is_file(), f"Missing service module: {name}"
