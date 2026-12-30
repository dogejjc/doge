import argparse
import csv
import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import boards

PLAYERS_FILE = Path("players.json")
PLAYERS_EXAMPLE_FILE = Path("players.example.json")
LIVE_FILE = Path("live.json")
LIVE_EXAMPLE_FILE = Path("live.example.json")
IMPORT_DIR = Path("import")
TZ = ZoneInfo("Asia/Shanghai")


def read_json(path, default=None):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    if default is None:
        raise FileNotFoundError(path)
    return default


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def ensure_data_files():
    if not PLAYERS_FILE.exists():
        if PLAYERS_EXAMPLE_FILE.exists():
            PLAYERS_FILE.write_text(PLAYERS_EXAMPLE_FILE.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            write_json(PLAYERS_FILE, {"players": [], "alias_history": []})
    if not LIVE_FILE.exists():
        if LIVE_EXAMPLE_FILE.exists():
            LIVE_FILE.write_text(LIVE_EXAMPLE_FILE.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            write_json(LIVE_FILE, {"current_season": 9, "snapshots": [], "manual_records": []})


def ensure_owner():
    actor = os.environ.get("GITHUB_ACTOR", "")
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER", "")
    if not actor or not owner or actor != owner:
        raise PermissionError("Only the repository owner may change manual data")
    return "owner"


def parse_time(value):
    if not str(value or "").strip():
        return datetime.now(TZ).isoformat(timespec="seconds")
    normalized = str(value).strip().replace(" ", "T")
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=TZ)
    return parsed.isoformat(timespec="seconds")


def parse_season(value, fallback=9):
    text = str(value or "").strip().upper()
    if text.startswith("S"):
        text = text[1:]
    return int(text or fallback)


def find_player(config, player_id):
    if player_id == "老中医":
        player_id = "zangmu"
    player = next(
        (item for item in config.get("players", []) if player_id and player_id in (item.get("id"), item.get("name"), item.get("active_name"))),
        None,
    )
    if not player:
        raise ValueError(f"Unknown player: {player_id}")
    return player


def safe_import_path(value):
    path = Path(value or "").as_posix().lstrip("/")
    candidate = Path(path)
    if not path.startswith("import/") or ".." in candidate.parts:
        raise ValueError("Import file must be placed under import/")
    if not candidate.exists():
        raise FileNotFoundError(candidate)
    return candidate


def add_score(args, actor):
    ensure_data_files()
    config = read_json(PLAYERS_FILE)
    live = read_json(LIVE_FILE)
    player = find_player(config, args.player)
    score = int(args.score)
    if score < 0 or score > 30000:
        raise ValueError("Score is outside the accepted range")
    cutoff = None
    season = parse_season(args.season, live.get("current_season", 9))
    recorded_at = parse_time(args.time)
    for snapshot in sorted(live.get("snapshots", []), key=lambda x: x.get("captured_at", ""), reverse=True):
        if int(snapshot.get("season", 0)) == season and datetime.fromisoformat(snapshot["captured_at"]) <= datetime.fromisoformat(recorded_at):
            cutoff = snapshot.get("cutoff500")
            break
    record = {
        "captured_at": recorded_at,
        "season": season,
        "player_id": player["id"],
        "score": score,
        "rank": None,
        "found": False,
        "cutoff500": cutoff,
        "source": "manual",
        "entered_by": actor,
        "note": args.note.strip(),
    }
    records = live.setdefault("manual_records", [])
    duplicate = any(
        item.get("captured_at") == record["captured_at"]
        and item.get("player_id") == record["player_id"]
        and item.get("score") == record["score"]
        for item in records
    )
    if duplicate:
        raise ValueError("The same manual record already exists")
    records.append(record)
    records.sort(key=lambda item: item.get("captured_at", ""))
    write_json(LIVE_FILE, live)
    print(json.dumps(record, ensure_ascii=False))


def add_alias(args, actor):
    """The legacy Actions form must also match an exact, unambiguous board row."""
    ensure_data_files()
    config = read_json(PLAYERS_FILE)
    player = find_player(config, args.player)
    alias = args.alias.strip()
    board = boards.load_latest()
    found = boards.candidates(board, alias)
    if len(found) != 1:
        raise ValueError("Pick a unique current ID from the website leaderboard")
    apply_name(dict(player_id=player["id"], alias=alias, previous_aliases=player["aliases"],
                    season=board["season"], captured_at=board["captured_at"],
                    rank=found[0][0], score=found[0][1]), actor)


def apply_name(payload, actor):
    ensure_owner()
    config, live = read_json(PLAYERS_FILE), read_json(LIVE_FILE)
    player = find_player(config, payload["player_id"])
    n = boards.remap(config, live, player, payload, actor)
    write_json(PLAYERS_FILE, config)
    if n:
        write_json(LIVE_FILE, live)
    print(f"Verified {player['id']} against archive, recovered {n} matches.")


def duplicate_at(snapshots, requested_time):
    if not requested_time:
        return snapshots
    target = parse_time(requested_time)
    # The website supplies seconds. Only the manual Actions form may omit them.
    if len(requested_time) <= 16:
        matches = [s for s in snapshots if s["captured_at"][:16] == target[:16]]
        if len(matches) > 1:
            raise ValueError("Multiple records in this minute. Select an exact time on the website.")
        return matches
    return [s for s in snapshots if parse_time(s["captured_at"]) == target]


def resolve_duplicate(args, actor):
    ensure_data_files()
    config = read_json(PLAYERS_FILE)
    live = read_json(LIVE_FILE)
    player = find_player(config, args.player)
    season = parse_season(args.season, live.get("current_season", 9))
    score = int(args.score)
    rank = int(args.rank) if str(args.rank or "").strip() else None
    requested_time = str(args.time or "").strip()
    snapshots = [
        snapshot for snapshot in live.get("snapshots", [])
        if int(snapshot.get("season", 0)) == season
        and len(snapshot.get("players", {}).get(player["id"], {}).get("candidates", [])) > 1
    ]
    snapshots = duplicate_at(snapshots, requested_time)
    if not snapshots:
        raise ValueError("No matching duplicate-name snapshot was found")
    snapshot = snapshots[-1]
    state = snapshot["players"][player["id"]]
    candidates = [
        item for item in state.get("candidates", [])
        if int(item.get("score")) == score and (rank is None or int(item.get("rank")) == rank)
    ]
    if len(candidates) != 1:
        options = ", ".join(f"第{x.get('rank')}名/{x.get('score')}分" for x in state.get("candidates", []))
        raise ValueError(f"The score/rank must identify exactly one candidate. Available: {options}")
    chosen = candidates[0]
    selection_mode = getattr(args, "selection_mode", "owner")
    if selection_mode == "owner":
        for rule in live.get("duplicate_exclusions", []):
            if (
                int(rule.get("season", 0)) == season
                and rule.get("player_id") == player["id"]
                and int(rule.get("score")) == int(chosen.get("score"))
                and str(rule.get("from", "")) <= str(snapshot.get("captured_at", ""))
                and (not rule.get("until") or str(snapshot.get("captured_at", "")) < str(rule.get("until")))
            ):
                rule["until"] = snapshot.get("captured_at")
    snapshot["players"][player["id"]] = {
        "found": True,
        "rank": chosen.get("rank"),
        "score": chosen.get("score"),
        "matched_alias": chosen.get("matched_alias"),
        "candidates": state.get("candidates", []),
        "duplicate_selection": selection_mode,
        "resolved_duplicate": selection_mode == "owner",
        "resolved_by": actor,
        "resolved_at": datetime.now(TZ).isoformat(timespec="seconds"),
    }
    # Recalculate later automatic duplicate choices from the corrected anchor so one correction
    # can repair the following branch instead of forcing the owner to edit every half-hour point.
    previous_score = int(chosen.get("score"))
    after_target = False
    for later in live.get("snapshots", []):
        if later is snapshot:
            after_target = True
            continue
        if not after_target or int(later.get("season", 0)) != season:
            continue
        later_state = later.get("players", {}).get(player["id"], {})
        later_candidates = later_state.get("candidates", [])
        if len(later_candidates) > 1 and later_state.get("duplicate_selection") != "owner":
            active_exclusions = [
                rule for rule in live.get("duplicate_exclusions", [])
                if int(rule.get("season", 0)) == season
                and rule.get("player_id") == player["id"]
                and str(rule.get("from", "")) <= str(later.get("captured_at", ""))
                and (not rule.get("until") or str(later.get("captured_at", "")) < str(rule.get("until")))
            ]
            eligible = [
                item for item in later_candidates
                if not any(int(rule.get("score")) == int(item.get("score")) for rule in active_exclusions)
            ] or later_candidates
            next_choice = min(
                eligible,
                key=lambda item: (
                    abs(int(item.get("score") or 0) - previous_score),
                    int(item.get("rank") or 999999),
                ),
            )
            later_state.update({
                "found": True,
                "rank": next_choice.get("rank"),
                "score": next_choice.get("score"),
                "matched_alias": next_choice.get("matched_alias"),
                "duplicate_selection": "auto",
                "duplicate_selection_reason": "closest_previous_score_after_correction",
                "duplicate_exclusions_applied": len(later_candidates) - len(eligible),
            })
            previous_score = int(next_choice.get("score"))
        elif later_state.get("found") and isinstance(later_state.get("score"), (int, float)):
            previous_score = int(later_state.get("score"))
    write_json(LIVE_FILE, live)
    action = "corrected" if selection_mode == "owner" else "auto-selected after exclusion"
    print(f"Duplicate {action}: {player['name']} = rank {chosen.get('rank')}, score {chosen.get('score')}, snapshot {snapshot.get('captured_at')}")


def exclude_duplicate(args, actor):
    ensure_data_files()
    config = read_json(PLAYERS_FILE)
    live = read_json(LIVE_FILE)
    player = find_player(config, args.player)
    season = parse_season(args.season, live.get("current_season", 9))
    excluded_score = int(args.score)
    excluded_rank = int(args.rank) if str(args.rank or "").strip() else None
    requested_time = str(args.time or "").strip()
    snapshots = [
        snapshot for snapshot in live.get("snapshots", [])
        if int(snapshot.get("season", 0)) == season
        and len(snapshot.get("players", {}).get(player["id"], {}).get("candidates", [])) > 1
    ]
    snapshots = duplicate_at(snapshots, requested_time)
    if not snapshots:
        raise ValueError("No matching duplicate-name snapshot was found")
    snapshot = snapshots[-1]
    candidates = snapshot["players"][player["id"]].get("candidates", [])
    excluded = [
        item for item in candidates
        if int(item.get("score")) == excluded_score
        and (excluded_rank is None or int(item.get("rank")) == excluded_rank)
    ]
    if len(excluded) != 1:
        options = ", ".join(f"第{x.get('rank')}名/{x.get('score')}分" for x in candidates)
        raise ValueError(f"The excluded score/rank must identify exactly one candidate. Available: {options}")
    if sum(1 for item in candidates if int(item.get("score")) == excluded_score) > 1:
        raise ValueError("Multiple same-name candidates share this score; use '更正同名账号' with the correct rank instead")
    rules = live.setdefault("duplicate_exclusions", [])
    rule = {
        "season": season,
        "player_id": player["id"],
        "from": snapshot.get("captured_at"),
        "score": excluded_score,
        "candidate_rank_at_exclusion": excluded[0].get("rank"),
        "entered_by": actor,
        "added_at": datetime.now(TZ).isoformat(timespec="seconds"),
    }
    if not any(
        int(item.get("season", 0)) == season
        and item.get("player_id") == player["id"]
        and item.get("from") == rule["from"]
        and int(item.get("score")) == excluded_score
        for item in rules
    ):
        rules.append(rule)
    active_exclusions = [
        item for item in rules
        if int(item.get("season", 0)) == season
        and item.get("player_id") == player["id"]
        and str(item.get("from", "")) <= str(snapshot.get("captured_at", ""))
        and (not item.get("until") or str(snapshot.get("captured_at", "")) < str(item.get("until")))
    ]
    remaining = [
        item for item in candidates
        if not any(int(rule_item.get("score")) == int(item.get("score")) for rule_item in active_exclusions)
    ]
    if not remaining:
        raise ValueError("All duplicate-name candidates have been excluded; use '更正同名账号' to restore the correct one")
    current_state = snapshot["players"][player["id"]]
    current_match = next(
        (
            item for item in remaining
            if int(item.get("score")) == int(current_state.get("score") or -1)
            and int(item.get("rank")) == int(current_state.get("rank") or -1)
        ),
        None,
    )
    if current_match:
        chosen = current_match
    else:
        earlier = [
            item for item in live.get("snapshots", [])
            if int(item.get("season", 0)) == season
            and str(item.get("captured_at", "")) < str(snapshot.get("captured_at", ""))
            and item.get("players", {}).get(player["id"], {}).get("found")
        ]
        previous_score = earlier[-1]["players"][player["id"]].get("score") if earlier else None
        if isinstance(previous_score, (int, float)):
            chosen = min(remaining, key=lambda item: (abs(int(item.get("score")) - int(previous_score)), int(item.get("rank") or 999999)))
        else:
            chosen = min(remaining, key=lambda item: int(item.get("rank") or 999999))
    write_json(LIVE_FILE, live)
    args.score = str(chosen.get("score"))
    args.rank = str(chosen.get("rank"))
    args.time = str(snapshot.get("captured_at"))
    args.selection_mode = "owner" if len(remaining) == 1 else "auto"
    resolve_duplicate(args, actor)
    print(f"Excluded duplicate candidate: rank {excluded[0].get('rank')}, score {excluded[0].get('score')}; {len(remaining)} candidate(s) remain")


def apply_duplicate_issue(args, actor):
    """Apply a duplicate-name decision encoded by the public website in an owner issue."""
    lines = [line.strip() for line in str(args.body or "").splitlines() if line.strip()]
    if not lines or lines[0] != "DOGE_DUPLICATE_ACTION_V1":
        raise ValueError("This issue is not a valid duplicate-name action")
    payload = {}
    for line in lines[1:]:
        if "=" in line:
            key, value = line.split("=", 1)
            payload[key.strip()] = value.strip()
    required = ("action", "player_id", "season", "captured_at", "score", "rank")
    missing = [key for key in required if not payload.get(key)]
    if missing:
        raise ValueError(f"Duplicate-name action is missing: {', '.join(missing)}")
    if payload["action"] not in ("select", "exclude"):
        raise ValueError("Unknown duplicate-name action")
    forwarded = argparse.Namespace(
        player=payload["player_id"],
        season=payload["season"],
        time=payload["captured_at"],
        score=payload["score"],
        rank=payload["rank"],
    )
    if payload["action"] == "select":
        resolve_duplicate(forwarded, actor)
    else:
        exclude_duplicate(forwarded, actor)


def apply_website_issue(args, actor):
    """Owner-only website requests. Public visitors can prepare, never authorize writes."""
    ensure_owner()
    # Browser form submissions may use CRLF instead of LF in the issue body.
    body = str(args.body or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if body.startswith("DOGE_DUPLICATE_ACTION_V1\n"):
        return apply_duplicate_issue(args, actor)
    marker, separator, encoded = body.partition("\n")
    if marker != "DOGE_OWNER_ACTION_V2" or not separator:
        raise ValueError("Invalid website request")
    payload = json.loads(encoded)
    if not isinstance(payload, dict):
        raise ValueError("Invalid request payload")
    action = payload.get("action")
    if action == "select_board_name":
        return apply_name(payload, actor)
    if action == "check_board":
        import tracker
        return tracker.main()
    if action == "set_season_start":
        ensure_data_files()
        live, config = read_json(LIVE_FILE), read_json(PLAYERS_FILE)
        season = parse_season(payload.get("season"), live.get("current_season", 9))
        if season != int(live.get("current_season", 9)) and not any(int(s.get("season", 0)) == season for s in live.get("snapshots", [])):
            raise ValueError("Unknown season")
        text = str(payload.get("start_date", "")).strip()
        parsed = datetime.strptime(text, "%Y-%m-%d")
        if parsed.strftime("%Y-%m-%d") != text:
            raise ValueError("Start date must use YYYY-MM-DD")
        if parsed.date() > datetime.now(TZ).date():
            raise ValueError("Start date cannot be in the future")
        first_dates = [datetime.fromisoformat(s["captured_at"]).astimezone(TZ).date() for s in live.get("snapshots", []) if int(s.get("season", 0)) == season and int(s.get("leaderboard_total") or 0) > 0]
        if first_dates and parsed.date() > min(first_dates):
            raise ValueError("Start date cannot be later than the first saved leaderboard")
        config.setdefault("season_start_dates", {})[str(season)] = text
        write_json(PLAYERS_FILE, config)
        print(f"Season S{season} start date set to {text}")
        return
    if action == "manual_score":
        # Reuse score validation, internal player lookup, append-only and duplicate checks.
        forwarded = argparse.Namespace(player=str(payload.get("player_id", "")),
            season=str(payload.get("season", "")), score=str(payload.get("score", "")),
            time=str(payload.get("captured_at", "")), note=str(payload.get("note", "")))
        if not forwarded.time:
            raise ValueError("Website requests require an explicit score timestamp")
        return add_score(forwarded, actor)
    if action not in ("acknowledge_group", "acknowledge_all"):
        raise ValueError("Unknown website action")
    ensure_data_files()
    config, live = read_json(PLAYERS_FILE), read_json(LIVE_FILE)
    season = parse_season(payload.get("season"), live.get("current_season", 9))
    end = parse_time(payload.get("end_time")) if payload.get("end_time") else None
    if not end:
        raise ValueError("Review requests require a cutoff timestamp")
    player_id, start = None, None
    if action == "acknowledge_group":
        player_id = find_player(config, str(payload.get("player_id", "")))["id"]
        if not payload.get("start_time"):
            raise ValueError("Missing group start")
        start = parse_time(payload["start_time"])
        if datetime.fromisoformat(start) > datetime.fromisoformat(end):
            raise ValueError("Invalid group range")
    season_snaps = [x for x in live.get("snapshots", []) if int(x.get("season", 0)) == season]
    if not any(datetime.fromisoformat(x["captured_at"]) == datetime.fromisoformat(end) for x in season_snaps):
        raise ValueError("Review cutoff is not a saved snapshot")
    now, count = datetime.now(TZ).isoformat(timespec="seconds"), 0
    for snapshot in season_snaps:
        at = datetime.fromisoformat(snapshot["captured_at"])
        if at > datetime.fromisoformat(end) or (start and at < datetime.fromisoformat(start)):
            continue
        for pid, state in snapshot.get("players", {}).items():
            if player_id and pid != player_id:
                continue
            if len(state.get("candidates", [])) <= 1 or state.get("duplicate_selection") == "owner" or state.get("duplicate_reviewed"):
                continue
            # Review only: no deletion, candidate rewriting or identity assertions.
            state.update(duplicate_reviewed=True, duplicate_reviewed_at=now, duplicate_reviewed_by=actor)
            count += 1
    if not count:
        raise ValueError("No unreviewed duplicate records in this range")
    write_json(LIVE_FILE, live)
    print(f"Reviewed {count} duplicate records; original scores and candidates preserved")


def merge_missing(existing, incoming):
    if not isinstance(existing, dict) or not isinstance(incoming, dict):
        return existing
    for key, value in incoming.items():
        if key not in existing or existing[key] is None:
            existing[key] = value
        elif isinstance(existing[key], dict) and isinstance(value, dict):
            merge_missing(existing[key], value)
    return existing


def merge_players(current, incoming):
    merge_missing(current.setdefault("season_start_dates", {}), incoming.get("season_start_dates", {}))
    by_id = {p.get("id"): p for p in current.get("players", []) if p.get("id")}
    for imported in incoming.get("players", []):
        pid = imported.get("id")
        if not pid:
            continue
        if pid not in by_id:
            current.setdefault("players", []).append(imported)
            by_id[pid] = imported
            continue
        target = by_id[pid]
        # After an explicit name switch a backup must not resurrect a retired alias.
        for alias in ([] if target.get("active_name") else imported.get("aliases", [])):
            if alias not in target.setdefault("aliases", []):
                target["aliases"].append(alias)
        for key in ("name", "color"):
            if not target.get(key) and imported.get(key):
                target[key] = imported[key]
    seen = {(x.get("player_id"), x.get("alias"), x.get("added_at")) for x in current.get("alias_history", [])}
    for item in incoming.get("alias_history", []):
        key = (item.get("player_id"), item.get("alias"), item.get("added_at"))
        if key not in seen:
            current.setdefault("alias_history", []).append(item)
            seen.add(key)
    return current


def merge_live(current, incoming):
    current["current_season"] = max(int(current.get("current_season", 9)), int(incoming.get("current_season", 9)))
    if incoming.get("archive_started_at"):
        current.setdefault("archive_started_at", incoming["archive_started_at"])
    for note in incoming.get("status_estimates", []):
        if note not in current.setdefault("status_estimates", []):
            current["status_estimates"].append(note)
    for meta in ("last_checked_at", "last_data_change_at"):
        if incoming.get(meta) and (not current.get(meta) or incoming[meta] > current[meta]):
            current[meta] = incoming[meta]

    snapshots = current.setdefault("snapshots", [])
    by_key = {(int(s.get("season", 0)), s.get("captured_at")): s for s in snapshots}
    for imported in incoming.get("snapshots", []):
        key = (int(imported.get("season", 0)), imported.get("captured_at"))
        if key in by_key:
            # Keep complete player states atomic. In particular, never merge a score
            # into an existing found=false record or overwrite a reviewed match.
            present = by_key[key]
            merge_missing(present, {k:v for k,v in imported.items() if k!="players"})
            for pid, state in imported.get("players", {}).items():
                current_state = present.setdefault("players", {}).get(pid)
                if not current_state:
                    present["players"][pid] = state
                elif (current_state.get("found") is False and current_state.get("score") is None
                      and current_state.get("rank") is None and not current_state.get("candidates")
                      and not current_state.get("duplicate_selection") and not current_state.get("duplicate_reviewed")
                      and not current_state.get("ambiguous")):
                    if (state.get("found") is True and type(state.get("score")) is int
                            and type(state.get("rank")) is int and 1 <= state["rank"] <= 500):
                        present["players"][pid] = state
                    elif not current_state.get("status_estimate") and state.get("status_estimate") in ("on","off"):
                        current_state["status_estimate"] = state["status_estimate"]
        else:
            snapshots.append(imported)
            by_key[key] = imported
    snapshots.sort(key=lambda s: (int(s.get("season", 0)), s.get("captured_at", "")))

    records = current.setdefault("manual_records", [])
    seen = {(int(r.get("season", 0)), r.get("captured_at"), r.get("player_id"), r.get("score")) for r in records}
    for imported in incoming.get("manual_records", []):
        key = (int(imported.get("season", 0)), imported.get("captured_at"), imported.get("player_id"), imported.get("score"))
        if key not in seen:
            records.append(imported)
            seen.add(key)
    records.sort(key=lambda r: (int(r.get("season", 0)), r.get("captured_at", ""), r.get("player_id", "")))
    exclusions = current.setdefault("duplicate_exclusions", [])
    seen_exclusions = {
        (int(item.get("season", 0)), item.get("player_id"), item.get("from"), item.get("score"))
        for item in exclusions
    }
    for imported in incoming.get("duplicate_exclusions", []):
        key = (int(imported.get("season", 0)), imported.get("player_id"), imported.get("from"), imported.get("score"))
        if key not in seen_exclusions:
            exclusions.append(imported)
            seen_exclusions.add(key)
    exclusions.sort(key=lambda item: (int(item.get("season", 0)), item.get("from", ""), item.get("player_id", "")))
    return current


def restore_json(args):
    ensure_data_files()
    source = safe_import_path(args.file)
    payload = read_json(source)
    incoming_live = payload.get("live", payload if "snapshots" in payload else {})
    incoming_players = payload.get("players") or payload.get("config")
    live = merge_live(read_json(LIVE_FILE), incoming_live)
    write_json(LIVE_FILE, live)
    if incoming_players:
        config = merge_players(read_json(PLAYERS_FILE), incoming_players)
        write_json(PLAYERS_FILE, config)
    print(f"Merged JSON backup from {source}: {len(incoming_live.get('snapshots', []))} snapshots, {len(incoming_live.get('manual_records', []))} manual records")


def import_csv(args):
    ensure_data_files()
    source = safe_import_path(args.file)
    config = read_json(PLAYERS_FILE)
    live = read_json(LIVE_FILE)
    player_by_name = {p.get("name"): p.get("id") for p in config.get("players", [])}
    player_ids = {p.get("id") for p in config.get("players", [])}
    groups = {}
    manual = []
    with source.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            captured = parse_time(row.get("记录时间") or row.get("captured_at") or "")
            season = parse_season(row.get("赛季") or row.get("season"), live.get("current_season", 9))
            pid = (row.get("主播ID") or row.get("player_id") or "").strip()
            if pid not in player_ids:
                pid = player_by_name.get((row.get("主播") or row.get("player") or "").strip())
            if not pid:
                continue
            source_name = (row.get("来源") or row.get("source") or "").strip()
            score_text = (row.get("分数") or row.get("score") or "").strip()
            rank_text = (row.get("排名") or row.get("rank") or "").strip()
            cutoff_text = (row.get("前500进榜线") or row.get("cutoff500") or "").strip()
            first_text = (row.get("第一名分数") or row.get("first_place_score") or "").strip()
            first_name = (row.get("第一名ID") or row.get("first_place_name") or "").strip() or None
            total_text = (row.get("榜单人数") or row.get("leaderboard_total") or "").strip()
            score = int(float(score_text)) if score_text else None
            cutoff = int(float(cutoff_text)) if cutoff_text else None
            first_score = int(float(first_text)) if first_text else None
            total = int(float(total_text)) if total_text else None
            if "手动" in source_name or source_name.lower() == "manual":
                if score is not None:
                    manual.append({"captured_at": captured, "season": season, "player_id": pid, "score": score, "rank": None, "found": False, "cutoff500": cutoff, "source": "manual", "entered_by": "import", "note": "CSV恢复"})
                continue
            key = (season, captured)
            snap = groups.setdefault(key, {"captured_at": captured, "season": season, "first_place_score": first_score, "first_place_name": first_name, "cutoff500": cutoff, "leaderboard_total": total, "players": {}})
            if snap.get("first_place_score") is None and first_score is not None:
                snap["first_place_score"] = first_score
            if not snap.get("first_place_name") and first_name:
                snap["first_place_name"] = first_name
            if snap.get("cutoff500") is None and cutoff is not None:
                snap["cutoff500"] = cutoff
            if snap.get("leaderboard_total") is None and total is not None:
                snap["leaderboard_total"] = total
            status = (row.get("榜单状态") or row.get("found") or "").strip()
            status_only = (source_name == "状态记录" and status in ("上榜", "未上榜")
                           and score is None and not rank_text)
            found = not status_only and (status in ("上榜", "true", "True", "1") or bool(rank_text))
            state = {"found": found, "rank": int(float(rank_text)) if rank_text else None, "score": score if found else None, "matched_alias": row.get("命中ID") or None}
            if status_only or (status in ("估计在榜", "模拟离榜") and not found):
                state["status_estimate"] = "on" if status in ("上榜", "估计在榜") else "off"
            if found and source_name in ("榜首回填", "全榜回填"):
                state["recovery_source"] = "archived_board" if source_name=="全榜回填" else "first_place_name+first_place_score"
            snap["players"][pid] = state

    incoming = {"current_season": max([live.get("current_season", 9)] + [s for s, _ in groups.keys()]), "snapshots": list(groups.values()), "manual_records": manual}
    merge_live(live, incoming)
    write_json(LIVE_FILE, live)
    print(f"Merged CSV from {source}: {len(groups)} snapshots, {len(manual)} manual records")


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="operation", required=True)
    sub.add_parser("init")

    score = sub.add_parser("score")
    score.add_argument("--player", required=True)
    score.add_argument("--score", required=True)
    score.add_argument("--time", default="")
    score.add_argument("--season", default="")
    score.add_argument("--note", default="")

    alias = sub.add_parser("alias")
    alias.add_argument("--player", required=True)
    alias.add_argument("--alias", required=True)

    resolve = sub.add_parser("resolve-duplicate")
    resolve.add_argument("--player", required=True)
    resolve.add_argument("--score", required=True)
    resolve.add_argument("--rank", default="")
    resolve.add_argument("--time", default="")
    resolve.add_argument("--season", default="")

    exclude = sub.add_parser("exclude-duplicate")
    exclude.add_argument("--player", required=True)
    exclude.add_argument("--score", required=True)
    exclude.add_argument("--rank", default="")
    exclude.add_argument("--time", default="")
    exclude.add_argument("--season", default="")

    issue = sub.add_parser("duplicate-issue")
    issue.add_argument("--body", required=True)

    website = sub.add_parser("website-issue")
    website.add_argument("--body", required=True)

    restore = sub.add_parser("restore-json")
    restore.add_argument("--file", required=True)
    csv_import = sub.add_parser("import-csv")
    csv_import.add_argument("--file", required=True)

    args = parser.parse_args()
    if args.operation == "init":
        ensure_data_files()
        print("Data files ready")
        return
    actor = ensure_owner()
    if args.operation == "score":
        add_score(args, actor)
    elif args.operation == "alias":
        add_alias(args, actor)
    elif args.operation == "resolve-duplicate":
        resolve_duplicate(args, actor)
    elif args.operation == "exclude-duplicate":
        exclude_duplicate(args, actor)
    elif args.operation == "duplicate-issue":
        apply_duplicate_issue(args, actor)
    elif args.operation == "website-issue":
        apply_website_issue(args, actor)
    elif args.operation == "restore-json":
        restore_json(args)
    elif args.operation == "import-csv":
        import_csv(args)


if __name__ == "__main__":
    main()
