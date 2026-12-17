"""Strict, optional personal detail payloads, with no free text or snapshot queries."""
import json
import math
import re
from datetime import date, datetime, timedelta


VITAL_UNITS = {
    "hrv": "ms", "rhr": "bpm", "bloodPressure": "mmHg", "cardioRecovery": "bpm",
    "whr": "bpm", "spo2": "%", "resp": "breaths/min", "vo2": "mL/kg/min", "breathing": "count",
    "walkSpeed": "km/h", "asymmetry": "%", "stepLength": "cm", "stairUp": "m/s", "stairDown": "m/s",
    "steadiness": "%", "weight": "kg", "bodyFat": "%", "leanMass": "kg", "ffmi": "kg/m²",
    "sleep": "h", "daylight": "min", "wtemp": "°C", "steps": "steps", "kcal": "kcal",
}
SOURCES = {
    "hrv": ("nightHRV_rmssd", "nightHRV_sdnn", "nightHRV_appleRMSSD"),
    "rhr": ("dayPulse", "nightPulse_phases", "nightPulse_wholeNight"),
    "bloodPressure": ("bloodPressurePair",), "breathing": ("sleepingBreathingDisturbances",),
    "kcal": ("activeEnergy",), "wtemp": ("wristTemperature",),
}


def _require(ok):
    if not ok:
        raise ValueError("invalid detail")


def _fields(obj, required, optional=""):
    needed = set(required.split())
    _require(isinstance(obj, dict) and needed <= set(obj) <= needed | set(optional.split()))


def _integer(value):
    _require(type(value) is int and 0 <= value < 2**63)


def _number(value):
    _require(type(value) in (float, int) and math.isfinite(value))


def _instant(value):
    _require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value))
    return datetime.fromisoformat(value[:-1])


def _goals(data):
    _fields(data, "today asOf targetSteps targetStandHours targetKcal configuredWeeklyMinutes",
            "steps standHours burnedSoFarKcal estimatedDailyBurnKcal intakeKcal")
    _require(date.fromisoformat(data["today"]).isoformat() == data["today"])
    _instant(data["asOf"])
    for key in data.keys() - {"today", "asOf"}:
        value = data[key]
        if key == "intakeKcal":
            _number(value)
            _require(value > 0)
        else:
            _integer(value)


def _week(data):
    _fields(data, "today minutes goal remainingMinutes weekPaused pauseIsActive", "pauseStart pauseEnd")
    for key in ("minutes", "goal", "remainingMinutes"):
        _integer(data[key])
    for key in ("weekPaused", "pauseIsActive"):
        _require(type(data[key]) is bool)
    for key in ("today", "pauseStart", "pauseEnd"):
        if key in data:
            _require(date.fromisoformat(data[key]).isoformat() == data[key])
    _require(("pauseStart" in data) == ("pauseEnd" in data))
    if "pauseStart" in data:
        _require(data["pauseStart"] <= data["pauseEnd"])


def _vital(data):
    _fields(data, "key source unit measuredAt value", "diastolic")
    key = data["key"]
    _require(data["unit"] == VITAL_UNITS[key])
    _require(data["source"] in SOURCES.get(key, ("vitalsSeries",)))
    _instant(data["measuredAt"])
    _number(data["value"])
    _require(("diastolic" in data) == (key == "bloodPressure"))
    if key == "bloodPressure":
        _integer(data["diastolic"])
        _require(data["diastolic"] > 0 and data["value"] > 0)


def _work(item, measure, optional=""):
    _fields(item, "weightKg " + measure, optional)
    _number(item["weightKg"])
    _require(item["weightKg"] >= 0)
    for key in item.keys() - {"weightKg"}:
        _integer(item[key])
    _require(item[measure] > 0)


def _performance(data):
    _fields(data, "exerciseID laterality interval sessions", "marks times")
    _require(re.fullmatch("[a-z][a-z0-9_]{0,63}", data["exerciseID"]))
    _require(data["laterality"] in ("both", "single", "two_dumbbells"))
    interval = data["interval"]
    _fields(interval, "start duration")
    start = _instant(interval["start"])
    _number(interval["duration"])
    end = start + timedelta(seconds=interval["duration"])
    _require(isinstance(data["sessions"], list) and data["sessions"])
    measure = None
    for session in data["sessions"]:
        _fields(session, "date totalSeconds sets", "warmup volumeKg")
        _require(start <= _instant(session["date"]) < end)
        _integer(session["totalSeconds"])
        if "warmup" in session:
            warmup = session["warmup"]
            _fields(warmup, "kind seconds")
            _require(warmup["kind"] in ("treadmill", "bike", "free"))
            _integer(warmup["seconds"])
            _require(0 < warmup["seconds"] <= session["totalSeconds"])
        if "volumeKg" in session:
            _number(session["volumeKg"])
            _require(session["volumeKg"] > 0)
        _require(isinstance(session["sets"], list) and session["sets"])
        for item in session["sets"]:
            if measure is None:
                measure = "reps" if "reps" in item else "seconds"
            _work(item, measure, "rpe rir")
    if "marks" in data:
        marks = data["marks"]
        _fields(marks, "repRecords", "bestE1RMKg")
        if "bestE1RMKg" in marks:
            _number(marks["bestE1RMKg"])
            _require(marks["bestE1RMKg"] > 0)
        _require(isinstance(marks["repRecords"], list))
        for record in marks["repRecords"]:
            _work(record, "reps")
    if "times" in data:
        _require(isinstance(data["times"], list))
        for record in data["times"]:
            _work(record, "seconds")


def size(value):
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode())


def valid(detail, context):
    try:
        _fields(detail, "version topic data")
        _require(type(detail["version"]) is int and detail["version"] == 1)
        _require(size(detail) <= 8192 and size(dict(context, coach_details_v1=detail)) <= 65536)
        validator = {"goals": _goals, "week": _week, "vital": _vital, "performance": _performance}
        validator[detail["topic"]](detail["data"])
        return True
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
        return False
