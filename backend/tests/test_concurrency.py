"""Eş zamanlı güncelleme testi: gerçek PostgreSQL ister, TEST_PG_URL tanımlı değilse atlanır."""
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import models, rules
from app.database import Base, get_db
from app.main import app

PG_URL = os.getenv("TEST_PG_URL")
pytestmark = pytest.mark.skipif(not PG_URL, reason="TEST_PG_URL tanımlı değil")

FUTURE = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) + timedelta(days=30)


@pytest.fixture()
def client():
    engine = create_engine(PG_URL, future=True)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    with Session() as db:
        for n in (1, 2):
            db.add(models.WorkOrder(id=f"WO-{n}", product="A", qty=1))
            db.add(models.Operation(id=f"OP-{n}", work_order_id=f"WO-{n}", index=1, machine_id="M1", name="Cut",
                                    start=FUTURE + timedelta(hours=n * 2), end=FUTURE + timedelta(hours=n * 2 + 1)))
        db.commit()

    def override():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override
    yield TestClient(app)
    app.dependency_overrides.clear()
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_concurrent_updates_cannot_overlap_on_same_machine(client, monkeypatch):
    original = rules.validate_update

    def slow_validate(*args, **kwargs):
        result = original(*args, **kwargs)
        time.sleep(0.5)  # okuma ile yazma arasını genişletir: kilit yoksa iki istek de geçer
        return result

    monkeypatch.setattr(rules, "validate_update", slow_validate)
    slot = {"start": (FUTURE + timedelta(hours=10)).isoformat(), "end": (FUTURE + timedelta(hours=11)).isoformat()}

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(lambda op: client.patch(f"/operations/{op}", json=slot).status_code, ["OP-1", "OP-2"]))

    assert sorted(codes) == [200, 409]
