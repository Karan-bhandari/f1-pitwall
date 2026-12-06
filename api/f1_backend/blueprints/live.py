import logging
from flask import Blueprint, Response, jsonify, request

from ..live_client import (
    LiveAuthError,
    LiveMediaNotFoundError,
    fetch_radio_audio,
    fetch_raw_snapshot,
    has_f1_credentials,
    normalize_snapshot,
)

logger = logging.getLogger(__name__)
live_bp = Blueprint("live", __name__)


def _error_json(message: str, code: str, status: int, include_auth: bool = False):
    body = {"error": message, "code": code}
    if include_auth:
        body["auth_configured"] = has_f1_credentials()
    return jsonify(body), status


@live_bp.route("/live/status", methods=["GET"])
def get_live_status():
    """Return lightweight live/recent session status for navigation and banner polling."""
    auth_configured = has_f1_credentials()
    try:
        snapshot = normalize_snapshot(fetch_raw_snapshot())
        is_live = bool(snapshot["session"].get("is_live"))
        payload = {
            "is_live": is_live,
            "auth_configured": auth_configured,
            "mode": "live" if is_live else "recent",
            "session": snapshot["session"],
            "track_status": snapshot["track_status"],
            "fetched_at": snapshot["fetched_at"],
        }
    except Exception as exc:
        logger.warning("Live status unavailable: %s", type(exc).__name__)
        payload = {
            "is_live": False,
            "auth_configured": auth_configured,
            "mode": "unavailable",
            "session": None,
            "track_status": None,
            "error": "Live timing is currently unavailable.",
        }
    return (
        jsonify(payload),
        200,
        {"Cache-Control": "public, s-maxage=15, stale-while-revalidate=30"},
    )


@live_bp.route("/live/snapshot", methods=["GET"])
def get_live_snapshot():
    """Return normalized F1 live timing snapshot cached briefly at Vercel's CDN edge."""
    try:
        snapshot = normalize_snapshot(fetch_raw_snapshot())
    except LiveAuthError:
        logger.warning("Live snapshot auth failed")
        return _error_json(
            "Live timing authentication failed.", "auth_error", 503, include_auth=True
        )
    except Exception as exc:
        logger.warning("Live snapshot upstream error: %s", type(exc).__name__)
        return _error_json(
            "Live timing feed is currently unavailable.",
            "upstream_unavailable",
            503,
            include_auth=True,
        )

    cc = (
        "public, s-maxage=4, stale-while-revalidate=6"
        if snapshot["session"].get("is_live")
        else "public, s-maxage=20, stale-while-revalidate=60"
    )
    return jsonify(snapshot), 200, {"Cache-Control": cc}


@live_bp.route("/live/radio-audio", methods=["GET"])
def get_live_radio_audio():
    """Proxy an authenticated F1 TeamRadio .mp3 clip with immutable edge caching."""
    try:
        audio_bytes = fetch_radio_audio(request.args.get("path", ""))
    except ValueError:
        return _error_json("Invalid team radio clip path.", "bad_path", 400)
    except LiveMediaNotFoundError:
        return _error_json("Team radio clip not found.", "not_found", 404)
    except LiveAuthError:
        logger.warning("Live radio auth failed")
        return _error_json(
            "Live timing authentication failed.", "auth_error", 503, include_auth=True
        )
    except Exception as exc:
        logger.warning("Live radio upstream error: %s", type(exc).__name__)
        return _error_json(
            "Team radio audio is currently unavailable.", "upstream_unavailable", 502
        )

    return Response(
        audio_bytes,
        status=200,
        mimetype="audio/mpeg",
        headers={"Cache-Control": "public, max-age=86400, s-maxage=86400"},
    )
