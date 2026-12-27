import gzip
import io
import json
import re

import requests
from django.db import transaction

from decks.models import DeckCard

from .models import Card

BULK_DATA_INDEX_URL = "https://api.scryfall.com/bulk-data"
# Scryfall rejects requests carrying a default HTTP-library User-Agent —
# it requires a custom one identifying the application.
SCRYFALL_REQUEST_HEADERS = {
    "User-Agent": "MythicTrack/1.0 (personal EDH stats tracker)",
    "Accept": "application/json",
}

LAND_TYPE_PATTERN = re.compile(r"\bLand\b")

# Deliberately a modest pattern set, not an exhaustive one — Scryfall's bulk
# data has no functional tags (those live only on the separate
# tagger.scryfall.com, with no bulk API), so roles are inferred from oracle
# text/type line. This will misclassify edge cases; tune the patterns against
# real decks over time rather than trying to get it perfect up front.
#
# Matching runs per clause (sentence / ability line) on oracle text with
# reminder text stripped, so parenthesised explanations like cycling's
# "(…Discard this card: Draw a card.)" or Treasure's "(…{T}, Sacrifice this
# artifact: Add one mana…)" never count toward a role.
REMINDER_TEXT_PATTERN = re.compile(r"\([^)]*\)")
CLAUSE_SPLIT_PATTERN = re.compile(r"(?<=[.!?])\s+|\n+")

# Only ramp that puts lands onto the battlefield — a tutor that sends a land
# to hand (Expedition Map) fixes colours but doesn't accelerate mana.
RAMP_PATTERNS = [
    re.compile(
        r"search your library for [^.]*?\b(?:lands?|plains|islands?|swamps?|mountains?|forests?)\b[^.]*?"
        r"onto the battlefield",
        re.IGNORECASE,
    ),
    re.compile(r"plays? an additional land", re.IGNORECASE),
    re.compile(r"put (?:a|that|the|up to \w+) land cards?.*onto the battlefield", re.IGNORECASE),
    # Treasure makers (Smothering Tithe, Dockside Extortionist). Matched on
    # the token name itself, since the Treasure's mana ability lives only in
    # the stripped reminder text.
    re.compile(r"\bcreates? [^.]*?\btreasure tokens?\b", re.IGNORECASE),
]
MANA_ABILITY_PATTERN = re.compile(r"\{T\}[^.:]*:\s*add\b", re.IGNORECASE)

# Counts big enough that any "draw N for each…"/"that many" effect beats the
# discard it's paired with.
VARIABLE_COUNT = 99
NUMBER_WORDS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
_COUNT = r"a|an|one|two|three|four|five|six|seven|eight|nine|ten|x|\d+|that many|cards? equal to"
DRAW_PATTERN = re.compile(rf"\bdraws? (?P<n>{_COUNT})\b(?P<rest>[^.,]*)", re.IGNORECASE)
DISCARD_PATTERN = re.compile(rf"\bdiscards? (?P<n>{_COUNT}|your hand)\b", re.IGNORECASE)
# Draws that aren't card advantage for you: an opponent's / everyone's draw.
OTHER_PLAYER_DRAW_PATTERN = re.compile(
    r"(?:opponents?|each player|that player|its controller|their controller|any player|a player)\s+$",
    re.IGNORECASE,
)
# Draws that are a trigger/replacement condition, not an effect — "Whenever
# you draw a card, …", "If you would draw a card, …".
DRAW_CONDITION_PATTERN = re.compile(r"\b(?:whenever|would|first)\b", re.IGNORECASE)

REMOVAL_PATTERNS = [
    re.compile(r"\b(?:destroy|exile) (?:up to (?:\w+) )?(?:another )?target\b", re.IGNORECASE),
    re.compile(r"\b(?:destroy|exile) (?:all|each)\b", re.IGNORECASE),
    re.compile(r"\bcounter target\b", re.IGNORECASE),
    re.compile(
        r"\breturn (?:up to \w+ )?(?:another )?(?:target|all|each) [^.]*? to (?:its|their) owner(?:'s|s'|s)? hands?",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:target|each)(?: other)? (?:player|opponent)s? sacrifices?\b", re.IGNORECASE),
    re.compile(r"\b(?:target|all|each)\b[^.]*? gets? -(?:\d+|x)/-(?:\d+|x)\b", re.IGNORECASE),
    re.compile(
        r"\bdeals? (?:\d+|x|damage equal to [^.]*?) (?:damage )?to "
        r"(?:target|any target|up to one target|each creature|each other creature|each opponent's creature)",
        re.IGNORECASE,
    ),
    re.compile(r"\bfights? (?:up to one )?(?:another )?target\b", re.IGNORECASE),
    re.compile(r"\bowner of target [^.]*? shuffles", re.IGNORECASE),
    re.compile(r"\bput target [^.]*? on (?:the )?(?:top|bottom) of (?:its|their) owner(?:'s|s'|s)? library", re.IGNORECASE),
]
# A removal-shaped phrase aimed at your own stuff (flicker: "Exile target
# creature you control, then return it…") or at a graveyard (graveyard hate:
# "Exile target card from a graveyard") isn't removal. "you don't control"
# deliberately doesn't match "you control".
REMOVAL_EXCLUSION_PATTERN = re.compile(r"\byou control\b|\bgraveyards?\b", re.IGNORECASE)


def _clauses(oracle_text: str) -> list[str]:
    stripped = REMINDER_TEXT_PATTERN.sub("", oracle_text)
    return [c for c in CLAUSE_SPLIT_PATTERN.split(stripped) if c.strip()]


def _count(token: str, rest: str = "") -> int:
    token = token.lower()
    if token in NUMBER_WORDS:
        n = NUMBER_WORDS[token]
    elif token.isdigit():
        n = int(token)
    else:
        return VARIABLE_COUNT
    return VARIABLE_COUNT if re.search(r"\bfor each\b", rest, re.IGNORECASE) else n


def _is_ramp(clauses: list[str], is_land: bool) -> bool:
    # Lands are counted under their own role: a fetch land "searching for a
    # land" or a land tapping for mana isn't extra acceleration.
    if is_land:
        return False
    return any(p.search(c) for c in clauses for p in RAMP_PATTERNS) or any(
        MANA_ABILITY_PATTERN.search(c) for c in clauses
    )


def _is_draw(clauses: list[str]) -> bool:
    for clause in clauses:
        for m in DRAW_PATTERN.finditer(clause):
            before = clause[: m.start()]
            if OTHER_PLAYER_DRAW_PATTERN.search(before):
                continue
            # Only the text since the last comma — "Whenever this attacks,
            # draw a card" is an effect, "Whenever you draw a card" isn't.
            if DRAW_CONDITION_PATTERN.search(before.rsplit(",", 1)[-1]):
                continue
            drawn = _count(m.group("n"), m.group("rest"))
            # Loot / rummage in the same ability ("Draw a card, then discard
            # a card", "Discard a card: Draw a card") is card selection, not
            # card advantage — only count it when it nets you cards.
            discarded = sum(
                0 if d.group("n").lower() == "your hand" else _count(d.group("n"))
                for d in DISCARD_PATTERN.finditer(clause)
            )
            if drawn > discarded:
                return True
    return False


def _is_removal(clauses: list[str]) -> bool:
    for clause in clauses:
        for pattern in REMOVAL_PATTERNS:
            for m in pattern.finditer(clause):
                # The matched phrase plus the rest of its target description.
                target_phrase = m.group(0) + re.split(r"[,;:]", clause[m.end():], maxsplit=1)[0]
                if not REMOVAL_EXCLUSION_PATTERN.search(target_phrase):
                    return True
    return False


def classify_roles(oracle_text: str | None, type_line: str | None) -> list[str]:
    clauses = _clauses(oracle_text or "")
    is_land = bool(LAND_TYPE_PATTERN.search(type_line or ""))
    roles = []

    if is_land:
        roles.append("land")
    if _is_ramp(clauses, is_land):
        roles.append("ramp")
    if _is_draw(clauses):
        roles.append("draw")
    if _is_removal(clauses):
        roles.append("removal")

    return roles


def _face_joined(card: dict, field: str) -> str:
    """Scryfall splits DFC/split-card data across `card_faces` when the
    top-level field is empty."""
    top_level = card.get(field)
    if top_level:
        return top_level
    faces = card.get("card_faces") or []
    return " // ".join(f.get(field, "") for f in faces if f.get(field))


def sync_scryfall_cards() -> int:
    """Fetches Scryfall's live bulk-data index, follows the Oracle Cards
    entry's current download URI, classifies every card, and full-replaces
    the Card table (same full-replace convention as
    commanders.sync_commander_card_stats and decks.replace_deck_cards).

    Scryfall serves Oracle Cards as gzip-compressed JSONL (one JSON object
    per line), not a plain JSON array — decompress and parse line by line
    rather than a single response.json() call."""
    index_response = requests.get(BULK_DATA_INDEX_URL, headers=SCRYFALL_REQUEST_HEADERS, timeout=30)
    index_response.raise_for_status()
    oracle_entry = next(entry for entry in index_response.json()["data"] if entry["type"] == "oracle_cards")

    response = requests.get(oracle_entry["jsonl_download_uri"], headers=SCRYFALL_REQUEST_HEADERS, timeout=180)
    response.raise_for_status()

    # Oracle Cards includes non-deck objects (tokens, emblems, art series,
    # etc.) that don't have unique names the way real cards do — e.g. many
    # unrelated "Soldier" tokens all share that exact name, which would
    # violate the name primary key. Skip those layouts entirely.
    non_card_layouts = {"token", "double_faced_token", "emblem", "art_series", "vanguard", "scheme", "planar", "augment"}

    rows_by_name: dict[str, Card] = {}
    with gzip.GzipFile(fileobj=io.BytesIO(response.content)) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            card = json.loads(line)
            name = card.get("name")
            if not name or card.get("layout") in non_card_layouts:
                continue
            oracle_text = _face_joined(card, "oracle_text")
            type_line = _face_joined(card, "type_line")
            # Defensive dedupe-by-name safety net (first occurrence wins) in
            # case any other edge case produces a duplicate name — a full
            # bulk_create fails entirely on one collision, so this keeps the
            # sync robust against cases the layout filter above doesn't catch.
            rows_by_name.setdefault(
                name,
                Card(
                    name=name,
                    scryfall_id=card.get("id"),
                    mana_cost=card.get("mana_cost"),
                    cmc=card.get("cmc"),
                    type_line=type_line,
                    oracle_text=oracle_text,
                    color_identity=card.get("color_identity"),
                    roles=classify_roles(oracle_text, type_line),
                ),
            )

    rows = list(rows_by_name.values())
    with transaction.atomic():
        Card.objects.all().delete()
        Card.objects.bulk_create(rows, batch_size=2000)

    return len(rows)


def reclassify_card_roles() -> int:
    """Recomputes Card.roles from the stored oracle text / type line, so a
    change to classify_roles takes effect without re-downloading Scryfall's
    bulk data. Returns how many cards' roles changed."""
    changed = []
    for card in Card.objects.only("name", "oracle_text", "type_line", "roles").iterator(chunk_size=2000):
        roles = classify_roles(card.oracle_text, card.type_line)
        if roles != card.roles:
            card.roles = roles
            changed.append(card)
    with transaction.atomic():
        Card.objects.bulk_update(changed, ["roles"], batch_size=2000)
    return len(changed)


def get_sync_status() -> dict:
    latest = Card.objects.order_by("-synced_at").values_list("synced_at", flat=True).first()
    return {"card_count": Card.objects.count(), "synced_at": latest}


def get_deck_role_counts(deck_id) -> dict[str, int]:
    """Sums DeckCard.quantity per role by joining against Card.roles. Deck
    cards with no matching Card row (e.g. a name mismatch) are silently
    skipped — same "can't judge what we have no data for" stance as the
    recommendation engine."""
    counts = {"ramp": 0, "draw": 0, "removal": 0, "land": 0}
    deck_cards = DeckCard.objects.filter(deck_id=deck_id).exclude(is_commander=True)
    names = list(deck_cards.values_list("card_name", flat=True))
    roles_by_name = dict(Card.objects.filter(name__in=names).values_list("name", "roles"))

    for deck_card in deck_cards:
        for role in roles_by_name.get(deck_card.card_name, []):
            if role in counts:
                counts[role] += deck_card.quantity

    return counts
