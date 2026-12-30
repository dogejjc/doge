"""Validated public CN snapshots. The full archive stays in git, off the page's hot path."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

CN = timezone(timedelta(hours=8))
ARCHIVE = Path("archive")
LATEST = Path("leaderboard.json")


def validate(board):
    """Rank is the 1-based array index. Repeated names are valid and stay distinct."""
    stamp = datetime.fromisoformat(board["captured_at"])
    if stamp.utcoffset() != timedelta(hours=8) or int(board["season"]) < 9:
        raise ValueError("Unexpected leaderboard time or season")
    rows = board["rows"]
    n = min(int(board["total"]), 500)
    if not n or n != len(rows):
        raise ValueError("Incomplete leaderboard")
    prev = None
    for tag, score in rows:
        if (not isinstance(tag, str) or not tag.strip() or type(score) is not int
                or score < 0 or (prev is not None and score > prev)):
            raise ValueError("Invalid row or inconsistent page order")
        prev = score
    return board


def compact_board(season, captured_at, rows, total):
    order = [int(r["position"]) for r in rows]
    if order != list(range(1, len(rows) + 1)):
        raise ValueError("Missing or repeated rank")
    return validate({"season": int(season), "captured_at": captured_at, "total": int(total),
                     "rows": [[r["battle_tag"].strip(), int(r["score"])] for r in rows]})


def archive_path(season, captured_at):
    day = datetime.fromisoformat(captured_at).astimezone(CN).date()
    return ARCHIVE / f"S{int(season)}" / f"{day.isoformat()}.jsonl"


def boards(season, since, through):
    folder = ARCHIVE / f"S{int(season)}"
    for path in sorted(folder.glob("????-??-??.jsonl")):
        if not since[:10] <= path.stem <= through[:10]:
            continue
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                row = json.loads(line)
                if int(row["season"]) == int(season) and since <= row["captured_at"] <= through:
                    yield validate(row)


def store(board):
    validate(board)
    path = archive_path(board["season"], board["captured_at"])
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(board, ensure_ascii=False, separators=(",", ":")) + "\n"
    if path.exists():
        prior = next(boards(board["season"], board["captured_at"], board["captured_at"]), None)
        if prior is not None and prior != board:
            raise ValueError("A different board already exists at this time")
        if prior is None:
            with path.open("a", encoding="utf-8", newline="\n") as file:
                file.write(line)
    else:
        with path.open("x", encoding="utf-8", newline="\n") as file:
            file.write(line)
    LATEST.write_text(line, encoding="utf-8")


def load_latest():
    return validate(json.loads(LATEST.read_text(encoding="utf-8")))


def candidates(board, tag):
    return [(i, score) for i, (name, score) in enumerate(board["rows"], 1) if name == tag]


def remap(config, live, player, payload, actor):
    """Use one active name. Match the exact row the owner saw, never the current rank alone."""
    latest = load_latest()
    season = int(payload["season"])
    tag = str(payload["alias"]).strip()
    pid = player["id"]
    selected_at = payload["captured_at"]
    if (season != int(live["current_season"]) or season != latest["season"]
            or selected_at > latest["captured_at"] or selected_at[:10] > datetime.now(CN).date().isoformat()):
        raise ValueError("Season changed or invalid capture. Reopen the picker.")
    if payload.get("previous_aliases") != player["aliases"]:
        raise ValueError("Player has changed. Reopen the picker.")
    if not tag or set(tag) == {"*"} or any(ord(c)<32 for c in tag) or any(c in tag for c in "<>"):
        raise ValueError("Hidden or invalid name")
    if any(tag in p.get("aliases", []) for p in config["players"] if p["id"] != pid):
        raise ValueError("Name is already tracked for another player")
    snap = next(boards(season, selected_at, selected_at), None)
    selected = (int(payload["rank"]), int(payload["score"]))
    if not snap or candidates(snap, tag) != [selected]:
        raise ValueError("No unique archived match for this name, rank and score")
    since = selected_at
    if payload.get("since"):
        since = datetime.strptime(payload["since"], "%Y-%m-%d").replace(tzinfo=CN).isoformat()
    if since > selected_at:
        raise ValueError("Backfill cannot start after the chosen board")
    # Until the owner requests a backfill, only update the chosen board and later observations.
    by_time = {s["captured_at"]: s for s in live["snapshots"] if int(s["season"]) == season}
    if selected_at not in by_time:
        raise ValueError("Selected source has no matching snapshot")
    manual = {r["captured_at"] for r in live.get("manual_records", []) if r.get("player_id")==pid and int(r["season"])==season}
    changed = 0
    for board in boards(season, since, latest["captured_at"]):
        t = board["captured_at"]
        s = by_time.get(t)
        if not s or t in manual:
            continue
        state = s["players"].get(pid)
        if (not state or state.get("found") is not False or state.get("score") is not None
                or state.get("rank") is not None or state.get("candidates") or state.get("ambiguous")
                or state.get("duplicate_selection") or state.get("duplicate_reviewed")):
            continue
        matches = candidates(board, tag)
        if len(matches) != 1:
            continue
        rank, score = matches[0]
        if any(p.get("rank")==rank or p.get("matched_alias")==tag for k,p in s["players"].items() if k!=pid):
            continue
        s["players"][pid] = dict(found=True, rank=rank, score=score, matched_alias=tag,
                                   recovery_source="archived_board", recovered_at=datetime.now(CN).isoformat(timespec="seconds"))
        changed += 1
    if player["aliases"] != [tag] or changed:
        config.setdefault("alias_history", []).append({
            "player_id":pid, "alias":tag, "replaces":player["aliases"], "added_at":datetime.now(CN).isoformat(timespec="seconds"),
            "entered_by":actor, "selected_at":selected_at, "since":since, "recovered":changed
        })
    player["aliases"] = [tag]
    player["active_name"] = tag
    if changed:
        live["last_data_change_at"] = datetime.now(CN).isoformat(timespec="seconds")
    return changed
