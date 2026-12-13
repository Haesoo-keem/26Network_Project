"""재시작해도 브로커 세션이 이어지도록 고정 client_id 와 지속 세션을 쓴다."""
from ingest import Ingest


def test_broker_session_survives_restart():
    a, b = (Ingest(None, "mosquitto", 1883, "p/x", "bridge", "pw") for _ in range(2))
    assert a.client._client_id == b.client._client_id == b"app-bridge"
    assert a.client._clean_session is False
