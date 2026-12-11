"""Tests for NHTSA JSON complaint client parsing."""
from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock

import httpx
import pytest

from signalwarn.nhtsa import NHTSAAPIError, NHTSAClient, _parse_date, _record_to_complaint


def test_record_to_complaint_reads_nested_products():
    """Live complaintsByVehicle nests make/model/year under products[]."""
    record = {
        "odiNumber": 11767936,
        "manufacturer": "Kia America, Inc.",
        "crash": False,
        "fire": False,
        "numberOfInjuries": 0,
        "numberOfDeaths": 0,
        "dateOfIncident": "09/18/2026",
        "dateComplaintFiled": "09/30/2026",
        "vin": "5XYRG4LC0MG",
        "components": "POWER TRAIN",
        "summary": "Transmission hesitation while merging.",
        "make": None,
        "model": None,
        "modelYear": None,
        "products": [
            {
                "type": "Vehicle",
                "productYear": "2021",
                "productMake": "KIA",
                "productModel": "SORENTO",
                "manufacturer": "Kia America, Inc.",
            }
        ],
    }
    c = _record_to_complaint(record)
    assert c is not None
    assert c.odi_number == "11767936"
    assert c.make == "KIA"
    assert c.model == "SORENTO"
    assert c.model_year == 2021
    assert c.date_complaint_filed == date(2026, 9, 30)
    assert c.date_of_incident == date(2026, 9, 18)
    assert c.component_raw == "POWER TRAIN"
    assert c.manufacturer == "Kia America, Inc."


def test_record_to_complaint_prefers_top_level_fields():
    """Top-level make/model/year still win when present (backward compatible)."""
    record = {
        "odiNumber": "10001",
        "make": "FORD",
        "model": "F-150",
        "modelYear": 2023,
        "manufacturer": "Ford Motor Company",
        "components": "ENGINE",
        "dateComplaintFiled": "2024-09-15T00:00:00.000Z",
        "products": [
            {
                "type": "Vehicle",
                "productYear": "2018",
                "productMake": "KIA",
                "productModel": "SORENTO",
            }
        ],
    }
    c = _record_to_complaint(record)
    assert c is not None
    assert c.make == "FORD"
    assert c.model == "F-150"
    assert c.model_year == 2023
    assert c.date_complaint_filed == date(2024, 9, 15)


def test_record_to_complaint_returns_none_without_vehicle_identity():
    assert _record_to_complaint({"odiNumber": "1"}) is None


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("09/30/2026", date(2026, 9, 30)),
        ("2024-09-15T00:00:00.000Z", date(2024, 9, 15)),
        ("20240115", date(2024, 1, 15)),
        (None, None),
        ("", None),
    ],
)
def test_parse_date_formats(raw, expected):
    assert _parse_date(raw) == expected


def _mock_resp(status: int, payload: dict | None = None, text: str = ""):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload or {}
    r.text = text
    return r


def test_complaints_for_vehicle_400_is_an_error_not_no_results(monkeypatch):
    """2026-12-09: the API said 400 / count 0 for the 2026 Explorer while the
    flat file had 81 complaints. A 400 must surface as an error."""
    monkeypatch.setattr("signalwarn.nhtsa.time.sleep", lambda _s: None)
    client = NHTSAClient()
    resp = _mock_resp(400, {"count": 0, "message": "Results returned successfully",
                            "results": []})
    client._client.get = MagicMock(return_value=resp)

    with pytest.raises(NHTSAAPIError, match="HTTP 400"):
        client.complaints_for_vehicle("FORD", "EXPLORER", 2026)
    # 4xx is not transient: no retry.
    assert client._client.get.call_count == 1
    client.close()


def test_complaints_for_vehicle_retries_5xx_then_raises(monkeypatch):
    monkeypatch.setattr("signalwarn.nhtsa.time.sleep", lambda _s: None)
    client = NHTSAClient()
    client._client.get = MagicMock(return_value=_mock_resp(500, text="boom"))

    with pytest.raises(NHTSAAPIError, match="HTTP 500"):
        client.complaints_for_vehicle("FORD", "F-150", 2020)
    assert client._client.get.call_count == 3
    client.close()


def test_complaints_for_vehicle_recovers_after_transient_503(monkeypatch):
    monkeypatch.setattr("signalwarn.nhtsa.time.sleep", lambda _s: None)
    client = NHTSAClient()
    ok = _mock_resp(200, {"results": [{
        "odiNumber": "1", "make": "FORD", "model": "F-150", "modelYear": 2026,
        "dateComplaintFiled": "11/01/2026", "components": "ENGINE",
    }]})
    client._client.get = MagicMock(side_effect=[_mock_resp(503), ok])
    out = client.complaints_for_vehicle("FORD", "F-150", 2026)
    assert [c.odi_number for c in out] == ["1"]
    client.close()


def test_complaints_for_vehicle_transport_error_is_nhtsa_error(monkeypatch):
    monkeypatch.setattr("signalwarn.nhtsa.time.sleep", lambda _s: None)
    client = NHTSAClient()
    client._client.get = MagicMock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(NHTSAAPIError, match="request failed"):
        client.complaints_for_vehicle("FORD", "F-150", 2020)
    client.close()
