from __future__ import annotations

import json
import re
from collections.abc import Iterable

# Curated starting catalogue based on the four tracked communities and the user's
# Reddit overhaul brief. RSS-discovered values are merged at runtime, never discarded.
DEFAULT_FLAIR_CATALOG: dict[str, tuple[str, ...]] = {
    "dota2": (
        "Fluff",
        "Discussion",
        "Discussion | Esports",
        "Video",
        "Clips | Esports",
        "Screenshot",
        "Screenshot | Esports",
        "Artwork",
        "News",
        "Article | Esports",
        "Shoutout",
        "Other",
        "Question",
        "Complaint",
        "Bug",
        "Suggestion",
    ),
    "deadlockthegame": (
        "Announcement",
        "Meme",
        "Meme (OC)",
        "Weekly Feedback",
        "Rumour",
        "Game Feedback",
        "Bug",
        "Performance & Tech-Support",
        "Suggestion",
        "Gameplay Meta",
        "Tips & Guides",
        "Question",
        "Complaint",
        "Fluff",
        "Video",
        "Highlights and Lowlights",
        "Screenshot",
        "Fan Art",
        "Fan Art (OC)",
        "Cosplay/Body-Art",
        "Community Meta",
        "Discussion",
        "PSA",
        "Esports News",
        "Esports Discussion",
        "Tournament",
        "Game Update",
        "Official Content",
    ),
    "wutheringwaves": (
        "General Discussion",
        "Fluff / Meme",
        "Media",
        "Technical Issue / Bug",
        "Fanart (Non-OC)",
        "Gameplay Help",
        "Endgame Content",
        "Fanart (OC)",
        "Gameplay Showcase",
        "Official News",
    ),
    "wutheringwavesleaks": (
        "Reliable",
        "Questionable",
        "Suspicious",
        "Official",
        "Speculation",
        "Story / New Area",
        "Clarification",
        "Misleading",
        "Megathread",
        "Showcase",
        "Concept Art",
    ),
}

# Defaults are intentionally conservative: only clearly unwanted formats are
# disabled. The semantic classifier remains responsible for content quality.
DEFAULT_DISABLED_FLAIRS: dict[str, frozenset[str]] = {
    # Only news-oriented DotA2 labels independently approve a post by default.
    # Fluff is not rejected by the semantic classifier; it simply cannot bypass it.
    "dota2": frozenset(
        {
            "fluff",
            "discussion",
            "discussion | esports",
            "video",
            "clips | esports",
            "screenshot",
            "screenshot | esports",
            "artwork",
            "shoutout",
            "other",
            "question",
            "complaint",
            "bug",
            "suggestion",
        }
    ),
    "deadlockthegame": frozenset(
        {
            "meme",
            "meme (oc)",
            "weekly feedback",
            "game feedback",
            "suggestion",
            "question",
            "complaint",
            "fluff",
            "video",
            "highlights and lowlights",
            "screenshot",
            "fan art",
            "fan art (oc)",
            "cosplay/body-art",
            "community meta",
            "discussion",
            "esports discussion",
        }
    ),
    "wutheringwaves": frozenset(
        {
            "general discussion",
            "fluff / meme",
            "media",
            "fanart (non-oc)",
            "gameplay help",
            "fanart (oc)",
            "gameplay showcase",
        }
    ),
    "wutheringwavesleaks": frozenset({"misleading", "megathread", "showcase", "concept art"}),
}


def default_flair_catalog(subreddit: str) -> tuple[str, ...]:
    return DEFAULT_FLAIR_CATALOG.get(subreddit.casefold(), ())


def default_disabled_flairs(subreddit: str) -> frozenset[str]:
    return DEFAULT_DISABLED_FLAIRS.get(subreddit.casefold(), frozenset())


def known_flairs_from_json(value: str | None, subreddit: str = "") -> frozenset[str]:
    """Return tags explicitly known to the saved editor or built-in catalogue.

    Newly observed RSS tags stay neutral until the user saves the flair editor.
    Legacy policies fall back to the curated catalogue for backwards compatibility.
    """
    known = {normalize_flair(tag) for tag in default_flair_catalog(subreddit)}
    if not value:
        return frozenset(known)
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return frozenset(known)
    if isinstance(parsed, dict):
        saved = parsed.get("known")
        if isinstance(saved, list):
            known.update(
                normalized
                for item in saved
                if isinstance(item, str) and (normalized := normalize_flair(item))
            )
    return frozenset(known)


_SPACE_RE = re.compile(r"\s+")
_SUBREDDIT_TAG_RE = re.compile(r"^(?:https?://(?:www\.)?reddit\.com)?/?r/[^/]+/?$", re.I)


def normalize_flair(value: str) -> str:
    """Normalize flair text for stable, case-insensitive policy matching."""
    return _SPACE_RE.sub(" ", value.casefold().replace("_", " ").replace("-", " ")).strip()


def extract_flair_tags(
    values: Iterable[str],
    subreddit: str = "",
) -> tuple[str, ...]:
    """Return actual flair terms, excluding RSS subreddit/community labels."""
    result: list[str] = []
    seen: set[str] = set()
    community = normalize_flair(subreddit.removeprefix("r/").strip("/"))
    for raw in values:
        value = str(raw).strip()
        if (
            not value
            or _SUBREDDIT_TAG_RE.fullmatch(value)
            or (community and normalize_flair(value.removeprefix("r/").strip("/")) == community)
        ):
            continue
        normalized = normalize_flair(value)
        if normalized and normalized not in seen:
            seen.add(normalized)
            result.append(value)
    return tuple(result)


def disabled_flairs_from_json(value: str | None, subreddit: str = "") -> frozenset[str]:
    """Resolve explicit, legacy or default per-subreddit flair settings safely."""
    if not value:
        return default_disabled_flairs(subreddit)
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default_disabled_flairs(subreddit)
    if isinstance(parsed, dict):
        disabled = parsed.get("disabled", [])
        if not isinstance(disabled, list):
            return default_disabled_flairs(subreddit)
        return frozenset(
            normalized
            for item in disabled
            if isinstance(item, str) and (normalized := normalize_flair(item))
        )
    # The old schema was an allow-list. Empty means "use recommended defaults";
    # a non-empty legacy list is resolved against the known community catalogue.
    if isinstance(parsed, list):
        if not parsed:
            return default_disabled_flairs(subreddit)
        allowed = {
            normalize_flair(item)
            for item in parsed
            if isinstance(item, str) and normalize_flair(item)
        }
        return frozenset(
            normalized
            for tag in default_flair_catalog(subreddit)
            if (normalized := normalize_flair(tag)) and normalized not in allowed
        )
    return default_disabled_flairs(subreddit)


def passes_flair_policy(
    tags: Iterable[str],
    disabled: frozenset[str],
    known: frozenset[str] | None = None,
) -> bool:
    """Approve only known, enabled tags; unknown tags remain neutral.

    A neutral/unknown tag never blocks a semantic approval. It simply cannot
    independently bypass semantic classification until the tag is saved in
    the per-subreddit flair editor.
    """
    normalized = {normalize_flair(tag) for tag in tags if normalize_flair(tag)}
    if not normalized:
        return True
    if any(tag in disabled for tag in normalized):
        return False
    return known is None or bool(normalized & known)


def disabled_flairs_for_editor(
    value: str | None,
    observed_tags: Iterable[str],
    subreddit: str = "",
) -> frozenset[str]:
    """Resolve defaults or convert the legacy allow-list for the editor."""
    if not value:
        return default_disabled_flairs(subreddit)
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default_disabled_flairs(subreddit)
    if isinstance(parsed, dict):
        return disabled_flairs_from_json(value, subreddit)
    if not isinstance(parsed, list) or not parsed:
        return default_disabled_flairs(subreddit)
    allowed = {
        normalize_flair(item) for item in parsed if isinstance(item, str) and normalize_flair(item)
    }
    return frozenset(
        normalized
        for tag in observed_tags
        if (normalized := normalize_flair(tag)) and normalized not in allowed
    )
