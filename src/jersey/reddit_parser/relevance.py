from __future__ import annotations

import re
from dataclasses import dataclass

from jersey.parsers.rss import FeedEntry


@dataclass(frozen=True, slots=True)
class Relevance:
    categories: frozenset[str]
    score: int
    reason: str

    @property
    def relevant(self) -> bool:
        return bool(self.categories - {"OTHER"}) and self.score >= 3


# Patterns intentionally describe concepts and combinations, not mandatory headline labels.
_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "OFFICIAL_NEWS": (
        re.compile(r"\b(official(?:ly)?|devs?|developers?|studio|publisher)\b.{0,55}\b(confirm(?:ed|s)?|reveal(?:ed|s)?|announce(?:d|s)?|show(?:ed|s)?|share(?:d|s)?)\b", re.I),
        re.compile(r"\b(confirm(?:ed|s)?|reveal(?:ed|s)?|announce(?:d|s)?|statement)\b.{0,55}\b(developers?|devs?|studio|publisher)\b", re.I),
        re.compile(r"\b(developer|dev)\s+(?:update|letter|blog|post|statement)\b", re.I),
    ),
    "ANNOUNCEMENT": (
        re.compile(r"\b(announc(?:e|ed|ement|ing)|reveal(?:ed|s)?|unveil(?:ed|s)?|teaser|trailer|showcase)\b", re.I),
        re.compile(r"\b(new|next|upcoming)\s+(characters?|heroes|weapons?|maps?|modes?|season|event|expansion|dlc)\b", re.I),
    ),
    "UPDATE": (
        re.compile(r"\b(update|updated|updating|version|build|client|test server|pts|beta)\s*(?:v|#)?\s*\d+(?:\.\d+){0,3}\b", re.I),
        re.compile(r"\b(major|next|upcoming|latest|new)\s+(game\s+)?(update|patch|version|build)\b", re.I),
        re.compile(r"\bofficial\s+(?:game\s+)?update\b", re.I),
        re.compile(r"\b(upcoming|next)\s+changes?\s+(?:to|for)\s+(?:the\s+)?game\b", re.I),
        re.compile(r"\b(game|gameplay)\s+(?:is\s+)?(changing|updated|getting|will get)\b", re.I),
    ),
    "PATCH_NOTES": (
        re.compile(r"\b(patch(?:\s*(?:v|#)?\d+(?:\.\d+)*)?\s*notes?|patch\s*(?:v|#)?\d+(?:\.\d+)*|patch|hotfix|release\s+notes?|balance\s+(?:changes?|update|pass)|nerf(?:ed|s)?|buff(?:ed|s)?|rework(?:ed|s)?)\b", re.I),
        re.compile(r"\b(fixes?|adjustments?|tuning)\b.{0,45}\b(weapons?|characters?|heroes|maps?|gameplay|balance)\b", re.I),
    ),
    "LEAK": (
        re.compile(r"\b(leaks?|leaked|leaking|dataminer(?:s)?)\b", re.I),
        re.compile(r"\b(not\s+supposed\s+to\s+be\s+(?:seen|known)|早期内容|未公开内容)\b", re.I),
    ),
    "DATAMINE": (
        re.compile(r"\b(data[- ]?min(?:e|ed|ing)|datamined|strings?\s+extracted|text\s+strings?\s+found)\b", re.I),
        re.compile(r"\b(extracted|dumped)\b.{0,45}\b(files?|assets?|strings?|audio|icons?|models?)\b", re.I),
    ),
    "GAME_DISCOVERY": (
        re.compile(r"\b(found|discovered|uncovered|hidden|added)\b.{0,65}\b(game\s+)?(files?|assets?|strings?|voice ?lines?|models?|textures?|icons?|animations?|references?)\b", re.I),
        re.compile(r"\b(in\s+the\s+(?:latest|new|current)\s+build|game\s+files|client\s+files|unused\s+assets?)\b", re.I),
    ),
    "UPCOMING_CONTENT": (
        re.compile(r"\b(upcoming|next|future|ภายหน้า)\b.{0,65}\b(characters?|heroes|operators?|weapons?|items?|maps?|modes?|mechanics?|events?|seasons?|content|features?|skins?|bosses?)\b", re.I),
        re.compile(r"\b(next\s+week|coming\s+soon|in\s+the\s+next\s+update|next\s+season)\b", re.I),
        re.compile(r"\b(roadmap|battle\s+pass|season\s+\d+|new\s+(?:character|map|mode|weapon|mechanic|event))\b", re.I),
    ),
}

_GAME_CONTEXT = re.compile(
    r"\b(game|gaming|gameplay|character|hero|operator|weapon|item|map|mode|"
    r"mechanic|season|battle pass|dlc|expansion|boss|quest|event|server|"
    r"patch|update|build|version|devs?|developers?|studio|roster|skin|"
    r"ability|perk|loadout|ranked|matchmaking|loot|raid|dungeon)\b",
    re.I,
)
_NOISE = {
    "meme": re.compile(r"\b(memes?|shitposts?|jokes?|funny|humou?r|lol)\b", re.I),
    "fan_art": re.compile(r"\b(fan\s?art|cosplay|drawing|illustration|made\s+this|my\s+art)\b", re.I),
    "gameplay_media": re.compile(r"\b(gameplay\s+clip|highlight|screenshot|photo\s+mode|clip\s+of)\b", re.I),
    "guide": re.compile(r"\b(guides?|tutorials?|walkthroughs?|tips\s+and\s+tricks|how\s+to\s+play)\b", re.I),
    "personal_opinion": re.compile(r"\b(my\s+(?:review|opinion|thoughts|experience)|review|rating|hot\s+take)\b", re.I),
}
_QUESTION_ONLY = re.compile(
    r"^\s*(how|what|why|when|where|who|does|do|did|is|are|can|could|"
    r"should|would|anyone|anybody)\b.{0,180}\?\s*$",
    re.I,
)
_DISCUSSION_LABEL = re.compile(r"\b(discussion|speculation|theory|rumou?r|thoughts?)\b", re.I)
_UNVERIFIED_THEORY = re.compile(r"\b(theory|speculation|rumou?r|maybe|might|could)\b", re.I)


def classify_entry(entry: FeedEntry) -> Relevance:
    """Classify an RSS entry using title, description, author and Reddit flair."""
    title = entry.title or ""
    summary = entry.summary or ""
    categories_text = " ".join(entry.categories)
    author = entry.author or ""
    title_text = title.casefold()
    body = f"{title}\n{summary}"
    searchable = f"{body}\n{categories_text}"
    game_context = bool(_GAME_CONTEXT.search(searchable))
    category_hits: set[str] = set()
    evidence: list[str] = []

    for category, patterns in _PATTERNS.items():
        for pattern in patterns:
            if pattern.search(searchable):
                category_hits.add(category)
                evidence.append(category.lower())
                break

    if game_context and re.search(r"\b(official|developer|dev team|community manager)\b", author, re.I):
        category_hits.add("OFFICIAL_NEWS")
        evidence.append("official/developer author")

    # Context can turn informal headlines into useful signals without accepting
    # generic "something big" posts that contain no game-specific information.
    if game_context and re.search(
        r"\b(something big|big news|more info|new information|here'?s what we know)\b",
        searchable,
        re.I,
    ):
        category_hits.add("UPCOMING_CONTENT")
        evidence.append("game-context teaser")

    # Reddit flair is useful evidence, but never the sole reason to reject a post.
    flair = categories_text.casefold()
    if re.search(r"\b(datamine|data mine)\b", flair):
        category_hits.add("DATAMINE")
    if re.search(r"\bleak\b", flair):
        category_hits.add("LEAK")
    if re.search(r"\b(official|announcement|news)\b", flair):
        category_hits.add("ANNOUNCEMENT")
    if re.search(r"\b(patch notes|update)\b", flair):
        category_hits.add("PATCH_NOTES" if "patch" in flair else "UPDATE")

    if not game_context:
        # Explicit leak/datamine/official language still needs a game-content anchor.
        category_hits = {
            category
            for category in category_hits
            if category in {"OFFICIAL_NEWS", "ANNOUNCEMENT", "LEAK", "DATAMINE"}
            and re.search(r"\b(game|gameplay|character|weapon|map|update|build|version)\b", searchable, re.I)
        }

    score = len(category_hits) * 2
    if game_context:
        score += 1
    if summary and any(pattern.search(summary) for patterns in _PATTERNS.values() for pattern in patterns):
        score += 1

    noise_reasons = [reason for reason, pattern in _NOISE.items() if pattern.search(title_text)]
    if noise_reasons and not ({"LEAK", "DATAMINE", "GAME_DISCOVERY", "PATCH_NOTES"} & category_hits):
        return Relevance(frozenset({"OTHER"}), 0, "content type: " + ", ".join(noise_reasons))

    if _QUESTION_ONLY.search(title) and not (
        {"OFFICIAL_NEWS", "ANNOUNCEMENT", "PATCH_NOTES", "LEAK", "DATAMINE", "GAME_DISCOVERY"} & category_hits
    ):
        return Relevance(frozenset(), 0, "question without concrete news evidence")

    # A theory label is not a blanket exclusion. However, a post that only
    # speculates about upcoming content, with no patch/file/leak/official evidence,
    # remains ordinary discussion rather than a news item.
    concrete_evidence = {"OFFICIAL_NEWS", "ANNOUNCEMENT", "UPDATE", "PATCH_NOTES", "LEAK", "DATAMINE", "GAME_DISCOVERY"}
    if _UNVERIFIED_THEORY.search(f"{title} {categories_text}") and not (concrete_evidence & category_hits):
        return Relevance(frozenset(), 0, "unverified theory without concrete evidence")

    # Discussion flair is not a blanket exclusion when the body contains news.
    if _DISCUSSION_LABEL.search(categories_text) and not category_hits:
        return Relevance(frozenset(), 0, "discussion flair without news evidence")

    if not category_hits:
        return Relevance(frozenset(), 0, "no concrete game-news signals")
    if score < 3:
        return Relevance(frozenset(), score, "insufficient game-news context")
    return Relevance(frozenset(category_hits), score, ", ".join(sorted(set(evidence))) or "contextual game news")


def is_relevant(entry: FeedEntry) -> bool:
    """Compatibility wrapper used by existing parser callers."""
    return classify_entry(entry).relevant
