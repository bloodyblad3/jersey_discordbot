from __future__ import annotations

import re
import typing

_SIGNAL_CATEGORIES = frozenset(
    {
        "OFFICIAL_NEWS",
        "ANNOUNCEMENT",
        "UPDATE",
        "PATCH_NOTES",
        "LEAK",
        "DATAMINE",
        "GAME_DISCOVERY",
        "UPCOMING_CONTENT",
        "BUG_FIXES",
        "KNOWN_ISSUES",
        "HOTFIX",
        "GAMEPLAY_FINDING",
        "ESPORTS_NEWS",
        "ROSTER_CHANGE",
        "GUIDE",
    }
)

# Patterns describe an event plus enough game context to distinguish a news item
# from a post that merely mentions a word such as "patch", "update" or "leak".
_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "OFFICIAL_NEWS": (
        re.compile(
            r"\b(?:devs?|developers?|the studio|publisher|community managers?)\b"
            r".{0,70}\b(?:confirm(?:ed|s)?|announc(?:ed|es|e)|reveal(?:ed|s)?|"
            r"said|stat(?:ed|es)|shar(?:ed|e)|teas(?:ed|es))\b",
            re.I,
        ),
        re.compile(
            r"\b(?:confirm(?:ed|s)?|announc(?:ed|es|e)|reveal(?:ed|s)?|"
            r"statement|officially)\b.{0,70}\b"
            r"(?:developers?|devs?|studio|publisher|community manager)\b",
            re.I,
        ),
        re.compile(
            r"\bdeveloper(?:s)?\s+(?:update|letter|blog|post|statement|notes)\b",
            re.I,
        ),
        re.compile(
            r"\bofficial(?:ly)?\s+(?:confirm(?:ed|s)?|announce(?:d|ment)|"
            r"reveal(?:ed)?|statement)\b.{0,60}\b"
            r"(?:character|hero|weapon|map|mode|season|event|release date|"
            r"expansion|update|version)\b",
            re.I,
        ),
        re.compile(r"\bразработчик[и]?\s+подтвердил[аи]?\b|\bстудия\s+объявил[аи]?\b", re.I),
    ),
    "ANNOUNCEMENT": (
        re.compile(
            r"\b(?:new|next|upcoming)\s+(?:characters?|hero(?:es)?|agents|operators?|"
            r"weapons?|maps?|modes?|seasons?|events?|expansions?|items?|"
            r"mechanics?|features?|skins?)\b.{0,45}\b"
            r"(?:revealed|announced|unveiled|teased|showcased|confirmed)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:reveal(?:ed|s)?|unveil(?:ed|s)?|announc(?:ed|es|ement)|"
            r"showcase|first look|teaser|trailer)\b.{0,65}\b"
            r"(?:characters?|hero(?:es)?|agents|operators?|weapons?|maps?|modes?|"
            r"seasons?|events?|expansions?|items?|mechanics?|features?|skins?)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:release|launch)\s+date\b.{0,35}\b"
            r"(?:announced|confirmed|revealed|set|shared)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:нов(?:ый|ые)|новая)\s+(?:персонаж|герой|оружие|карта|режим)\b.{0,35}\b(?:анонсирован|показан|раскрыт)",
            re.I,
        ),
    ),
    "UPDATE": (
        re.compile(
            r"\b(?:next|upcoming|major|latest)\s+(?:game\s+)?"
            r"(?:update|patch|version|build)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:new|more)\s+(?:information|info|details)\b.{0,50}\b"
            r"(?:version|update|patch)\s*(?:v|#)?\s*\d+(?:\.\d+){0,3}\b",
            re.I,
        ),
        re.compile(
            r"\b(?:version|update|build)\s*(?:v|#)?\s*\d+(?:\.\d+){0,3}\b"
            r".{0,45}\b(?:available|released|live|out|coming|details|"
            r"information|changes)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:upcoming|next)\s+changes?\s+(?:to|for)\s+(?:the\s+)?game\b",
            re.I,
        ),
        re.compile(
            r"\bhere'?s what we know\b.{0,55}\b(?:next|upcoming)\s+"
            r"(?:game\s+)?update\b",
            re.I,
        ),
        re.compile(
            r"\b(?:следующ(?:ее|его)|новое)\s+обновлени[ея]\b|"
            r"\bобновлени[ея]\s+\d+(?:\.\d+){0,3}\b",
            re.I,
        ),
    ),
    "PATCH_NOTES": (
        re.compile(r"\bofficial(?:ly)?\s+(?:game\s+)?patch\s+notes?\b", re.I),
        re.compile(
            r"\b(?:patch|release)\s+notes?\b.{0,45}\b"
            r"(?:live|out|published|released|available|include|list|detail)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:live|out|published|released|available)\b.{0,45}\b"
            r"(?:patch|release)\s+notes?\b",
            re.I,
        ),
        re.compile(
            r"\b(?:patch|hotfix)\s*(?:v|#)?\s*\d+(?:\.\d+){0,3}\b.{0,65}\b"
            r"(?:changes?|fixes?|buffs?|nerfs?|reworks?|adjustments?|"
            r"balance|weapons?|characters?)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:balance changes?|buffs?|nerfs?|reworks?|recoil adjustments?|"
            r"tuning changes?|bug fixes?)\b.{0,45}\b"
            r"(?:weapons?|characters?|hero(?:es)?|abilities|maps?|gameplay|"
            r"classes|operators?)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:weapons?|characters?|hero(?:es)?|abilities|operators?)\b"
            r".{0,40}\b(?:buffed|nerfed|reworked|adjusted|balanced)\b",
            re.I,
        ),
        re.compile(r"\b(?:патч|баланс)\b.{0,45}\b(?:изменен|усилен|ослаблен|исправлен)", re.I),
    ),
    "BUG_FIXES": (
        re.compile(
            r"\b(?:bug fixes?|bugfix(?:es)?|fix(?:es)?|fixed|resolved|patched|addressed|"
            r"hotfixed|mitigated)\b.{0,75}\b"
            r"(?:bugs?|glitches?|exploits?|crashes?|issues?|errors?|disconnects?|"
            r"matchmaking|login|servers?|performance|fps|stuttering)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:bugs?|glitches?|exploits?|crashes?|issues?|errors?|disconnects?|"
            r"matchmaking|login|servers?|performance|fps|stuttering)\b"
            r".{0,75}\b(?:fixed|resolved|patched|addressed|hotfixed|mitigated)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:bug fixes?|bugfix(?:es)?|fixes?)\b.{0,65}\b"
            r"(?:in|with|included in|part of)\s+(?:the\s+)?"
            r"(?:patch|hotfix|update|build|version)\s*(?:v|#)?\d*(?:\.\d+){0,3}\b",
            re.I,
        ),
        re.compile(
            r"\b(?:critical|major|game[- ]breaking|serious|reproducible)\b"
            r".{0,35}\b(?:bug|glitch|exploit|crash|issue)\b"
            r".{0,55}\b(?:found|discovered|confirmed|introduced|affecting)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:bug|glitch|exploit|crash|issue)\b.{0,55}\b"
            r"(?:found in the latest|discovered in the latest|confirmed in|"
            r"introduced in the latest|affecting ranked|breaking matchmaking)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:исправлен[а-я]*|исправлени[ея]|устранен[а-я]*|починен[а-я]*)\b"
            r".{0,55}\b(?:ошибк[а-я]*|баг[а-я]*|вылет[а-я]*|эксплойт[а-я]*)\b",
            re.I,
        ),
    ),
    "KNOWN_ISSUES": (
        re.compile(
            r"\b(?:known issues?|developers? (?:are )?aware|studio is aware|"
            r"acknowledge(?:d|s)?|under investigation|investigating|working on a fix|"
            r"temporary workaround)\b.{0,90}\b"
            r"(?:bugs?|glitches?|crashes?|issues?|errors?|disconnects?|"
            r"matchmaking|login|servers?|performance|fps)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:bugs?|glitches?|crashes?|issues?|errors?|disconnects?|"
            r"matchmaking|login|servers?|performance|fps)\b.{0,90}\b"
            r"(?:known issue|being investigated|acknowledged by|developers? are aware|"
            r"studio is aware|workaround|being worked on)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:известн[а-я]* проблем[а-я]*|разработчик[и]?\s+знают|"
            r"проблем[а-я]* расследуется|работают над исправлением)\b",
            re.I,
        ),
    ),
    "HOTFIX": (
        re.compile(
            r"\b(?:hotfix(?:es)?|hot[- ]?patch|emergency maintenance|"
            r"out[- ]of[- ]band update)\b.{0,70}\b"
            r"(?:released|deployed|live|available|fix(?:es|ed)?|address(?:es|ed)?|"
            r"servers?|crashes?|bugs?|issues?|balance|changes?)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:released|deployed|live|available)\b.{0,60}\b"
            r"(?:hotfix(?:es)?|hot[- ]?patch)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:аварийн[а-я]*|срочн[а-я]*)\b.{0,45}\b"
            r"(?:исправлен[а-я]*|обновлени[ея]|обслуживани[ея])\b",
            re.I,
        ),
    ),
    "LEAK": (
        re.compile(
            r"\b(?:leaks?|leaked|leaking)\b.{0,65}\b"
            r"(?:characters?|hero(?:es)?|agents|operators?|weapons?|maps?|modes?|"
            r"items?|skins?|seasons?|events?|expansions?|abilities|"
            r"voice lines|assets|files|roadmap|battle pass)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:characters?|hero(?:es)?|weapons?|maps?|modes?|items?|skins?|"
            r"seasons?|events?|expansions?|abilities|voice lines|assets|files)\b"
            r".{0,65}\b(?:leaked|leaks?|leaking)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:утечк[аи]|слив)\b.{0,60}\b(?:персонаж|оружие|карта|режим|сезон|файл)",
            re.I,
        ),
    ),
    "DATAMINE": (
        re.compile(
            r"\b(?:data[- ]?min(?:e|ed|ing)|datamined)\b.{0,65}\b"
            r"(?:files?|assets?|strings?|voice lines?|models?|textures?|icons?|"
            r"animations?|characters?|weapons?|maps?|items?|abilities)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:extracted|dumped)\b.{0,50}\b"
            r"(?:files?|assets?|strings?|voice lines?|models?|textures?|icons?|"
            r"audio|characters?|weapons?)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:files?|assets?|strings?|voice lines?)\b.{0,50}\b"
            r"(?:extracted|dumped|datamined|datamines?)\b",
            re.I,
        ),
        re.compile(r"\bдатамайн[а-я]*\b|\bизвлеченн[а-я]*\s+(?:файлы|строки|модели)\b", re.I),
    ),
    "GAME_DISCOVERY": (
        re.compile(
            r"\b(?:found|discovered|uncovered|spotted|added)\b.{0,65}\b"
            r"(?:game\s+)?(?:files?|assets?|strings?|voice lines?|models?|"
            r"textures?|icons?|animations?|references?)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:in|inside)\s+(?:the\s+)?(?:latest|new|current|test|public)\s+"
            r"(?:game\s+)?build\b.{0,60}\b"
            r"(?:files?|assets?|strings?|voice lines?|models?|references?)\b",
            re.I,
        ),
        re.compile(r"\b(?:game|client)\s+files\b|\bunused\s+(?:assets?|files?|strings?)\b", re.I),
        re.compile(
            r"\b(?:найден[а-я]*|обнаружен[а-я]*)\b.{0,55}\b(?:файл[а-я]*|строк[а-я]*|модел[а-я]*)\b",
            re.I,
        ),
    ),
    "UPCOMING_CONTENT": (
        re.compile(
            r"\b(?:upcoming|next|future)\b.{0,65}\b"
            r"(?:characters?|hero(?:es)?|agents|operators?|weapons?|items?|maps?|"
            r"modes?|mechanics?|events?|seasons?|content|features?|skins?|"
            r"bosses?|raids?|dungeons?|expansions?|updates?)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:next week|coming soon|in the next update|in a future update|"
            r"next season|next chapter|set to arrive|slated for)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:roadmap|battle pass|season\s+\d+|new\s+"
            r"(?:character|map|mode|weapon|mechanic|event|season))\b",
            re.I,
        ),
        re.compile(
            r"\bsomething big\b.{0,55}\b(?:next week|soon|tomorrow|"
            r"coming|happening|dropping)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:скоро|в следующем обновлении|в новом сезоне)\b.{0,55}\b(?:персонаж|оружие|карта|режим|контент)",
            re.I,
        ),
    ),
    "GAMEPLAY_FINDING": (
        re.compile(
            r"\b(?:new|hidden|unknown|undocumented)\s+(?:gameplay\s+)?"
            r"(?:mechanic|interaction|tech|strategy|combo)\b.{0,70}\b"
            r"(?:found|discovered|uncovered|works?|confirmed)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:found|discovered|uncovered|confirmed)\b.{0,70}\b"
            r"(?:hidden|new|undocumented)\s+(?:mechanic|interaction|tech|combo)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:unexpected|secret|hidden)\s+(?:interaction|mechanic|behavior)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:bug|glitch|exploit|physics error|collision issue)\b.{0,80}\b"
            r"(?:found|discovered|demonstrated|reproduced|reproducible|shows?)\b",
            re.I,
        ),
    ),
    "ESPORTS_NEWS": (
        re.compile(
            r"\b(?:tournament|championship|esports?|major|finals|qualifiers?|"
            r"league|series)\b.{0,100}\b(?:won|wins|defeated|beat|results?|"
            r"champion|qualified|eliminated|starts?|announced|scheduled)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:won|wins|defeated|beat|results?|champion|qualified|eliminated)\b"
            r".{0,100}\b(?:tournament|championship|esports?|major|finals|"
            r"qualifiers?|league|series)\b",
            re.I,
        ),
    ),
    "ROSTER_CHANGE": (
        re.compile(
            r"\b(?:roster|team)\b.{0,80}\b(?:change|changes|transfer|"
            r"signed|signs|joins?|leaves?|retires?|disbanded|rebuild)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:signed|joins?|leaves?|retires?|transferred|disbanded)\b"
            r".{0,80}\b(?:team|roster|organization|org)\b",
            re.I,
        ),
    ),
    "GUIDE": (
        re.compile(
            r"\b(?:guide|tutorial|tips?)\b.{0,100}\b"
            r"(?:new|hidden|undocumented|advanced|previously unknown|"
            r"mechanic|strategy|tech|combo|interaction)\b",
            re.I,
        ),
        re.compile(
            r"\b(?:new|hidden|undocumented|advanced)\b.{0,100}\b"
            r"(?:guide|tutorial|tips?)\b",
            re.I,
        ),
    ),
}

_GAME_CONTEXT = re.compile(
    r"\b(game|gaming|gameplay|character|hero|operator|agent|weapon|item|map|mode|"
    r"mechanic|season|battle pass|dlc|expansion|boss|quest|event|server|patch|"
    r"update|build|version|devs?|developers?|studio|roster|skin|ability|perk|"
    r"loadout|ranked|loot|raid|dungeon|files?|assets?|datamine|datamined|"
    r"bug|bugs|issue|issues|glitch|exploit|crash|hotfix|matchmaking|"
    r"performance|fps|disconnect|login|error|stutter|esports?|tournament|"
    r"championship|major|finals|qualifiers?|league|roster|team)\b|"
    r"\b(игр[ауы]|персонаж|геро[йя]|оружие|карта|режим|обновлени[ея]|"
    r"патч|сезон|разработчик|файл[а-я]*|датамайн[а-я]*|ошибк[а-я]*|"
    r"баг[а-я]*|вылет[а-я]*|исправлени[ея]|проблем[а-я]*)\b",
    re.I,
)

_CONTENT_OBJECT = re.compile(
    r"\b(characters?|hero(?:es)?|operators?|agents|weapons?|items?|maps?|arenas?|"
    r"modes?|mechanics?|events?|seasons?|skins?|abilities|perks|bosses?|"
    r"raids?|dungeons?|expansions?|dlc|battle pass|roadmap|voice lines?|"
    r"assets?|files?|strings?|models?|textures?|release date|bugs?|glitches?|"
    r"exploits?|crashes?|issues?|errors?|disconnects?|matchmaking|login|servers?|"
    r"performance|fps|stuttering|hotfixes?|version\s*"
    r"(?:v|#)?\s*\d+(?:\.\d+){0,3}|tournaments?|championships?|"
    r"esports?|rosters?|teams?|(?:game\s+)?(?:update|patch|build))\b|"
    r"\b(персонаж[а-я]*|геро[йя]|оружи[ея]|карт[ауы]|режим[а-я]*|"
    r"сезон[а-я]*|файл[а-я]*|обновлени[ея]|патч|ошибк[а-я]*|баг[а-я]*|"
    r"вылет[а-я]*|проблем[а-я]*|исправлени[ея])\b",
    re.I,
)

_SUBREDDIT_OBJECTS = {
    "dota2": re.compile(
        r"\b(?:facets?|innate abilities?|aghanim(?:'s)?\s+(?:shard|scepter)|"
        r"roshan|neutral items?|talent trees?|runes?|tormentors?|outposts?)\b",
        re.I,
    ),
    "deadlockthegame": re.compile(
        r"\b(?:patron|soul urns?|ziplines?|troopers?|guardians?|walkers?|"
        r"mid[- ]boss|flex slots?|parry|dash jumps?)\b",
        re.I,
    ),
    "wutheringwaves": re.compile(
        r"\b(?:resonators?|echo sets?|echoes?|tacet fields?|convene banners?|"
        r"convene|waveplates?|forte circuits?|sonance caskets?|regions?)\b",
        re.I,
    ),
    "wutheringwavesleaks": re.compile(
        r"\b(?:resonators?|echo sets?|echoes?|tacet fields?|convene banners?|"
        r"convene|waveplates?|forte circuits?|sonance caskets?|beta builds?|"
        r"game files?|character kits?|weapon kits?|regions?|banner leaks?)\b",
        re.I,
    ),
}


_NEWS_ACTION = re.compile(
    r"\b(confirm(?:ed|s)?|announc(?:ed|es|ement)|reveal(?:ed|s)?|unveil(?:ed|s)?|"
    r"teas(?:ed|es)|showcased?|shared|posted|said|stated|released?|launched?|"
    r"arriv(?:e|es|ed)|coming|dropping|go(?:es)? live|available|added|"
    r"introduc(?:ed|es)|includes?|contains?|found|discovered|uncovered|"
    r"extracted|dumped|datamined|leak(?:ed|s|ing)?|buffed|nerfed|reworked|adjusted|"
    r"changed|changes|fix(?:ed|es)?|resolved|patched|addressed|investigating|"
    r"acknowledged|aware|workaround|mitigated|hotfixed|rolled back|tuning|"
    r"published|listed|details?|appears?|wins?|defeated|beat|qualified|eliminated|"
    r"signed|joins?|leaves?|retires?|transferred)\b|"
    r"\b(подтвердил[аи]?|объявил[аи]?|показал[аи]?|выпустил[аи]?|"
    r"добавил[аи]?|найден[а-я]*|обнаружен[а-я]*|изменен[а-я]*|"
    r"исправлен[а-я]*|устранен[а-я]*|починен[а-я]*)\b",
    re.I,
)

_NOISE = {
    "meme": re.compile(r"\b(memes?|shitposts?|jokes?|funny|humou?r|lol)\b", re.I),
    "fan_art": re.compile(
        r"\b(fan\s?art|cosplay|drawing|illustration|made\s+this|my\s+art)\b",
        re.I,
    ),
    "gameplay_media": re.compile(
        r"\b(gameplay\s+clip|highlight|screenshot|photo\s+mode|clip\s+of|"
        r"raw\s+gameplay|montage)\b",
        re.I,
    ),
    "guide": re.compile(
        r"\b(guides?|tutorials?|walkthroughs?|tips\s+and\s+tricks|how\s+to\s+play)\b",
        re.I,
    ),
    "personal_opinion": re.compile(
        r"\b(my\s+(?:review|opinion|thoughts|experience)|reviews?|ratings?|"
        r"hot\s+take|personal\s+story)\b",
        re.I,
    ),
    "poll": re.compile(r"\b(polls?|surveys?|vote|voting)\b", re.I),
}

_QUESTION_ONLY = re.compile(
    r"^\s*(how|what|why|when|where|who|does|do|did|is|are|can|could|"
    r"should|would|anyone|anybody|что|когда|почему|кто|как)\b.{0,220}\?\s*$",
    re.I,
)
_DISCUSSION_LABEL = re.compile(r"\b(discussion|speculation|theory|rumou?r|thoughts?)\b", re.I)
_UNVERIFIED_LANGUAGE = re.compile(
    r"\b(theory|speculation|rumou?r|maybe|might|could|what if|probably)\b",
    re.I,
)
_OFFICIAL_AUTHOR = re.compile(
    r"\b(official|devs?|developers?|studio|publisher|community manager|verified)\b",
    re.I,
)
_HARD_EVIDENCE = frozenset(
    {
        "OFFICIAL_NEWS",
        "PATCH_NOTES",
        "LEAK",
        "DATAMINE",
        "GAME_DISCOVERY",
        "BUG_FIXES",
        "KNOWN_ISSUES",
        "HOTFIX",
        "GAMEPLAY_FINDING",
        "ESPORTS_NEWS",
        "ROSTER_CHANGE",
        "GUIDE",
    }
)


class FeedEntryLike(typing.Protocol):
    @property
    def title(self) -> str: ...

    @property
    def summary(self) -> str: ...

    @property
    def url(self) -> str: ...

    @property
    def author(self) -> str: ...

    @property
    def categories(self) -> tuple[str, ...]: ...


class Relevance(typing.NamedTuple):
    categories: frozenset[str]
    score: int
    reason: str

    @property
    def relevant(self) -> bool:
        return bool(self.categories & _SIGNAL_CATEGORIES) and self.score >= 3


def _matched_categories(text: str) -> set[str]:
    return {
        category
        for category, patterns in _PATTERNS.items()
        if any(pattern.search(text) for pattern in patterns)
    }


def _subreddit_specific_object(url: str, text: str) -> bool:
    match = re.search(r"/r/([^/]+)/", url, re.I)
    if match is None:
        return False
    pattern = _SUBREDDIT_OBJECTS.get(match.group(1).casefold())
    return bool(pattern and pattern.search(text))


def _reject(reason: str) -> Relevance:
    return Relevance(frozenset({"OTHER"}), 0, reason)


def classify_entry(entry: FeedEntryLike) -> Relevance:
    """Classify an RSS entry from its title, summary, author, flair and subreddit context."""
    title = entry.title or ""
    summary = entry.summary or ""
    categories_text = " ".join(entry.categories)
    author = entry.author or ""
    searchable = f"{title}\n{summary}"
    title_hits = _matched_categories(title)
    summary_hits = _matched_categories(summary)
    combined_hits = _matched_categories(searchable.replace("\n", " "))
    category_hits = title_hits | summary_hits | combined_hits
    subreddit_object = _subreddit_specific_object(entry.url, searchable)
    game_context = (
        bool(_GAME_CONTEXT.search(searchable))
        or bool(re.search(r"/r/[^/]+/", entry.url, re.I))
        or subreddit_object
    )
    content_object = bool(_CONTENT_OBJECT.search(searchable)) or subreddit_object
    news_action = bool(_NEWS_ACTION.search(searchable))

    if subreddit_object and news_action:
        if re.search(r"\b(?:datamin(?:e|ed|ing)|extracted|dumped)\b", searchable, re.I):
            category_hits.add("DATAMINE")
        elif re.search(r"\b(?:leak(?:ed|s|ing)?|beta(?:\s+build)?|test build)\b", searchable, re.I):
            category_hits.add("LEAK")
        elif re.search(r"\b(?:game files?|beta files?|assets?)\b", searchable, re.I):
            category_hits.add("GAME_DISCOVERY")
        elif re.search(
            r"\b(?:patch|balance|buff|nerf|rework(?:ed)?|adjust(?:ed|ment)?|changes?)\b",
            searchable,
            re.I,
        ):
            category_hits.add("PATCH_NOTES")
        elif re.search(
            r"\b(?:new|upcoming|next|announc(?:ed|ement)?|reveal(?:ed)?|"
            r"teas(?:ed|er)|coming)\b",
            searchable,
            re.I,
        ):
            category_hits.add("ANNOUNCEMENT")
        elif re.search(r"\b(?:found|discovered|uncovered)\b", searchable, re.I):
            category_hits.add("GAME_DISCOVERY")
    official_author = bool(_OFFICIAL_AUTHOR.search(author))

    # A generic "announcement" label is not enough on its own: require a game
    # object such as a character, map, update or release date.
    if "ANNOUNCEMENT" in category_hits and not content_object:
        category_hits.discard("ANNOUNCEMENT")

    # Known-issue announcements are important only when tied to an official source.
    # A generic player complaint must not become news solely because it says "bug".
    has_official_issue_source = official_author or bool(
        re.search(
            r"\b(?:developers?|devs?|studio|publisher|official support|support team|community team)\b",
            searchable,
            re.I,
        )
    )
    if "KNOWN_ISSUES" in category_hits and not has_official_issue_source:
        category_hits.discard("KNOWN_ISSUES")

    # A shipped hotfix is a concrete game update even when the title omits "patch notes".
    if "HOTFIX" in category_hits:
        category_hits.add("UPDATE")
        if re.search(
            r"\b(?:fix|fixed|fixes|bugs?|issues?|crashes?|balance|changes?)\b",
            searchable,
            re.I,
        ):
            category_hits.add("PATCH_NOTES")

    # Versioned updates and specific balance changes are useful evidence even
    # when a poster uses a short or conversational headline.
    if (
        content_object
        and news_action
        and re.search(
            r"\b(?:update|version|build)\s*(?:v|#)?\s*\d+(?:\.\d+){0,3}\b", searchable, re.I
        )
    ):
        category_hits.add("UPDATE")
    if content_object and re.search(
        r"\b(?:balance changes?|buffs?|nerfs?|reworks?|recoil adjustments?|"
        r"tuning changes?|bug fixes?)\b",
        searchable,
        re.I,
    ):
        category_hits.add("PATCH_NOTES")

    # RSS categories may be Reddit flairs, subreddit labels or feed metadata.
    # Treat a known flair as supporting evidence only when the post body also
    # describes a concrete game change or discovery.
    if content_object and news_action:
        flair = categories_text.casefold()
        if re.search(r"\b(datamine|data mine)\b", flair):
            category_hits.add("DATAMINE")
        if re.search(r"\bleak(?:s|ed)?\b", flair):
            category_hits.add("LEAK")
        if re.search(r"\b(announcement|official news)\b", flair):
            category_hits.add("ANNOUNCEMENT")
        if re.search(r"\b(patch notes|balance changes)\b", flair):
            category_hits.add("PATCH_NOTES")
        if re.search(r"\b(game update|updates?)\b", flair):
            category_hits.add("UPDATE")

    # Serious, reproducible bugs and exploits are actionable discoveries even
    # when a post does not describe a shipped fix yet.
    if (
        re.search(
            r"\b(?:critical|major|game[- ]breaking|serious|reproducible)\b"
            r".{0,35}\b(?:bug|glitch|exploit|crash|issue)\b",
            searchable,
            re.I,
        )
        and news_action
    ):
        category_hits.add("BUG_FIXES")

    # A known official account plus a factual update is meaningful even when
    # the headline is conversational (for example, "A new map is coming").
    if official_author and content_object and news_action:
        category_hits.add("OFFICIAL_NEWS")

    # A time-bound teaser can be useful even when the author avoids news labels.
    if re.search(
        r"\b(something big|big things|big news)\b.{0,55}\b"
        r"(next week|soon|tomorrow|coming|happening|dropping)\b",
        searchable,
        re.I,
    ):
        category_hits.add("UPCOMING_CONTENT")

    noise_reasons = [
        reason
        for reason, pattern in _NOISE.items()
        if pattern.search(title) or pattern.search(summary)
    ]
    # A meme label, screenshot or guide title is not overridden by a coincidental
    # word such as "patch". A factual summary containing the actual change is.
    technical_finding = bool(
        category_hits & {"BUG_FIXES", "GAME_DISCOVERY", "GAMEPLAY_FINDING", "HOTFIX", "GUIDE"}
    )
    if noise_reasons and not summary_hits and not technical_finding:
        return _reject("content type: " + ", ".join(noise_reasons))

    if _QUESTION_ONLY.search(title) and not category_hits:
        return _reject("question without concrete news evidence")

    speculative = bool(
        _DISCUSSION_LABEL.search(f"{title} {categories_text}") or _UNVERIFIED_LANGUAGE.search(title)
    )
    # Discussion/speculation labels are deliberately not hard exclusions.
    # They are rejected only when the post itself supplies no factual evidence.
    if speculative and not summary_hits and not (category_hits & _HARD_EVIDENCE):
        return _reject("speculation/discussion without concrete evidence")

    if not category_hits:
        return _reject("no concrete game-news signals")

    score = 2 * len(category_hits)
    if game_context:
        score += 1
    if summary_hits:
        score += 1
    if official_author and news_action:
        score += 1

    if score < 3:
        return _reject("insufficient game-news context")

    evidence = [f"title:{category}" for category in sorted(title_hits)]
    evidence.extend(f"summary:{category}" for category in sorted(summary_hits))
    if official_author and news_action:
        evidence.append("official author with factual update")
    if not evidence:
        evidence = [f"subreddit-context:{category}" for category in sorted(category_hits)]
    return Relevance(frozenset(category_hits), score, ", ".join(evidence))


def priority_for_categories(categories: typing.Iterable[str]) -> str:
    """Map accepted classifier categories to the user's P0-P7 priority scale."""
    values = set(categories)
    if values & {"OFFICIAL_NEWS", "ANNOUNCEMENT", "UPDATE", "HOTFIX"}:
        return "P0"
    if values & {"PATCH_NOTES", "LEAK", "DATAMINE", "UPCOMING_CONTENT"}:
        return "P1"
    if "GUIDE" in values and not values & {"BUG_FIXES", "KNOWN_ISSUES"}:
        return "P4"
    if values & {"GAME_DISCOVERY", "GAMEPLAY_FINDING", "BUG_FIXES", "KNOWN_ISSUES"}:
        return "P2"
    if values & {"ESPORTS_NEWS", "ROSTER_CHANGE"}:
        return "P3"
    if "GUIDE" in values:
        return "P4"
    if "MEME" in values:
        return "P5"
    if values & {"DISCUSSION", "QUESTION"}:
        return "P6"
    return "P7"


def is_relevant(entry: FeedEntryLike) -> bool:
    """Compatibility wrapper used by existing parser callers."""
    return classify_entry(entry).relevant
