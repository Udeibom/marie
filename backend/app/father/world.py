"""Deterministic Paris world engine: threads, dated beats, and schedule overrides."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo

from app.contracts import ScheduleState

PARIS_TZ = ZoneInfo("Europe/Paris")

BOOK_TITLE = "La Vie devant soi"
BOOK_ANCHOR_DATE = date(2026, 12, 14)
BOOK_ANCHOR_PAGE = 84
BOOK_PAGES_PER_DAY = 2
BOOK_TOTAL_PAGES = 274

INES_PRE_BIRTH_PHASE1_END = date(2027, 1, 9)
INES_FALSE_ALARM_DATE = date(2027, 1, 29)
INES_BIRTH_DATE = date(2027, 2, 6)
INES_AFTERMATH_END = date(2027, 2, 17)


@dataclass(frozen=True)
class ThreadDefinition:
    """Static definition, opinions, constraints, and optional advice menu for one thread."""

    key: str
    title: str
    summary: str
    opinions: tuple[str, ...]
    constraints: tuple[str, ...]
    advice_actions: tuple[str, ...] = ()


ADVICE_STANCES: tuple[str, ...] = ("will_try", "unsure", "refuses")


@dataclass(frozen=True)
class _WorldBeat:
    """Internal immutable beat entry before serialization to JSON-compatible dicts."""

    beat_id: str
    stage: str
    headline: str
    detail: str
    facts: dict[str, Any]

    def to_event(self, thread: str) -> dict[str, Any]:
        return {
            "thread": thread,
            "beat_id": self.beat_id,
            "headline": self.headline,
            "detail": self.detail,
            "stage": self.stage,
            "facts": dict(self.facts),
        }


THREADS: dict[str, ThreadDefinition] = {
    "lighting": ThreadDefinition(
        key="lighting",
        title="Exhibition lighting dispute with Benoît",
        summary=(
            "Preparing the upcoming photography exhibition at the Le Marais foundation while "
            "mediating Benoît's demands for expensive custom warm tungsten lighting."
        ),
        opinions=(
            "Benoît has a sharp eye for shadow, so his aesthetic instincts are rarely wrong.",
            "His sense of budget is nonexistent, and custom fixtures eat funds meant for framing and wall text.",
            "It drives Marie crazy when he marks walls or moves spots without checking with the registrar.",
        ),
        constraints=(
            "Marie cannot approve extra lighting spend over the foundation cap on her own; the director holds budget sign-off.",
            "Electrical load limits in the old Marais courtyard wing restrict how many track spots can run at once.",
        ),
        advice_actions=(
            "cut_scope",
            "ask_director",
            "compromise",
            "hold_firm",
            "give_in",
            "ignore",
        ),
    ),
    "ines": ThreadDefinition(
        key="ines",
        title="Inès's pregnancy, birth, and early motherhood",
        summary=(
            "Childhood best friend Inès in Vincennes is expecting her first baby on Saturday Feb 6, 2027."
        ),
        opinions=(
            "Inès overthinks every screw and checklist item when nervous, so Marie tries to stay steady and funny.",
            "Marie is quietly moved by watching her oldest friend step into parenthood.",
        ),
        constraints=(
            "Birth happens on 2027-02-06 in Paris time; never jump ahead before that date.",
        ),
    ),
    "lucas": ThreadDefinition(
        key="lucas",
        title="Occasional texts from Lucas in Lyon",
        summary=(
            "Marie's ex, a chef who moved to Lyon in 2024, still texts out of the blue every few days."
        ),
        opinions=(
            "She misses his effortless cooking instincts more than she wants to admit.",
            "She refuses to drop everything when he texts late, even if his messages still linger.",
        ),
        constraints=(
            "Lucas lives in Lyon and appears only through occasional messages on active days.",
        ),
    ),
    "reading": ThreadDefinition(
        key="reading",
        title="Reading Romain Gary's La Vie devant soi",
        summary="Slowly reading through Romain Gary's novel in the evenings and on the Metro.",
        opinions=(
            "Marie loves Momo's dry voice and finds the book both funny and heartbreaking.",
        ),
        constraints=(
            "Page count advances deterministically by calendar arithmetic from the anchor date.",
        ),
    ),
}


_LIGHTING_EARLY_BEATS: tuple[_WorldBeat, ...] = (
    _WorldBeat(
        beat_id="lighting_early_quote",
        stage="budget_clash",
        headline="Benoît sent a revised lighting plot asking for three extra warm tungsten spots.",
        detail=(
            "Benoît emailed a fresh lighting diagram before noon asking for three custom tungsten track "
            "spots that nearly double the hardware rental quote."
        ),
        facts={"dispute_phase": "early_prep"},
    ),
    _WorldBeat(
        beat_id="lighting_early_cap",
        stage="budget_clash",
        headline="The foundation director reminded Marie that the exhibition lighting budget is frozen.",
        detail=(
            "The director reviewed the spreadsheet with Marie and confirmed there is zero extra budget "
            "for bespoke fixtures unless another production line gets trimmed."
        ),
        facts={"dispute_phase": "early_prep"},
    ),
    _WorldBeat(
        beat_id="lighting_early_gels",
        stage="budget_clash",
        headline="Benoît argued that standard LED gallery spots flatten the skin tones in his portraits.",
        detail=(
            "Benoît brought colour gels into the main room and spent twenty minutes proving to Marie "
            "how cold the standard LED track looks on matte paper."
        ),
        facts={"dispute_phase": "early_prep"},
    ),
    _WorldBeat(
        beat_id="lighting_early_suppliers",
        stage="budget_clash",
        headline="Marie compared lighting rental quotes from two Belleville suppliers to find a compromise.",
        detail=(
            "Marie spent the afternoon calling two small rental houses near Belleville, hunting for "
            "warmer dimmable bulbs that fit the existing gallery tracks."
        ),
        facts={"dispute_phase": "early_prep"},
    ),
    _WorldBeat(
        beat_id="lighting_early_brass",
        stage="budget_clash",
        headline="Benoît asked for custom brass framing and pin-spot wiring on the centerpiece triptych.",
        detail=(
            "Benoît casually requested custom brass mounts and dedicated pin-spots for three prints "
            "without checking the registrar's schedule or the wiring plan."
        ),
        facts={"dispute_phase": "early_prep"},
    ),
)

_LIGHTING_PEAK_BEATS: tuple[_WorldBeat, ...] = (
    _WorldBeat(
        beat_id="lighting_peak_standoff",
        stage="dispute_active",
        headline="Benoît refused to sign off on the standard LED test and threatened to pull two prints.",
        detail=(
            "After seeing the morning test wall, Benoît dug in his heels on the warm tungsten spots "
            "and warned he would cut two key portraits rather than hang them under cold light."
        ),
        facts={"dispute_phase": "peak_dispute"},
    ),
    _WorldBeat(
        beat_id="lighting_peak_mediation",
        stage="dispute_active",
        headline="The director asked Marie to mediate between Benoît's wishlist and the gallery's fixed budget.",
        detail=(
            "Marie got caught in the middle again: the director wants the final rig locked this week, "
            "while Benoît keeps treating the budget cap like a rough suggestion."
        ),
        facts={"dispute_phase": "peak_dispute"},
    ),
    _WorldBeat(
        beat_id="lighting_peak_dimmer",
        stage="dispute_active",
        headline="Marie ran a side-by-side dimmer test; Benoît softened on the main wall but still wants stairwell spots.",
        detail=(
            "A warm-filtered dimmer test calmed Benoît down on the central wall, though he immediately "
            "shifted his campaign to extra overhead spots for the stairwell landing."
        ),
        facts={"dispute_phase": "peak_dispute"},
    ),
    _WorldBeat(
        beat_id="lighting_peak_deposit",
        stage="dispute_active",
        headline="The rental supplier warned Marie that custom tungsten fixtures need a deposit before Friday.",
        detail=(
            "The supplier called saying the warm tungsten heads will go to another Paris show unless "
            "Marie confirms the order, forcing a decision between holding firm or asking the director."
        ),
        facts={"dispute_phase": "peak_dispute"},
    ),
    _WorldBeat(
        beat_id="lighting_peak_tape",
        stage="dispute_active",
        headline="Benoît marked the gallery plaster with blue tape for six extra spots without asking.",
        detail=(
            "Marie walked into the east room to find blue painter's tape all over the ceiling beam "
            "where Benoît wants six new spots—more load than the old circuit can safely carry."
        ),
        facts={"dispute_phase": "peak_dispute"},
    ),
)

_LIGHTING_INSTALL_BEATS: tuple[_WorldBeat, ...] = (
    _WorldBeat(
        beat_id="lighting_install_electrician",
        stage="install_dispute",
        headline="The electricians pushed back on Benoît's ceiling track request because of the old Marais beams.",
        detail=(
            "Install crew checked the courtyard wing rafters and told Marie they cannot drill new "
            "heavy tracks where Benoît taped, leaving Marie to break the news to him."
        ),
        facts={"dispute_phase": "install_and_run"},
    ),
    _WorldBeat(
        beat_id="lighting_install_meter",
        stage="install_dispute",
        headline="Benoît arrived early with his own light meter and tried to delay the afternoon hang.",
        detail=(
            "Benoît measured every corner at nine sharp and asked Marie to hold the wall hang until "
            "the warm tungsten spots are cleared for the back room."
        ),
        facts={"dispute_phase": "install_and_run"},
    ),
    _WorldBeat(
        beat_id="lighting_install_contingency",
        stage="install_dispute",
        headline="The board cleared one small contingency line, forcing Marie to choose which single room gets custom spots.",
        detail=(
            "A modest contingency line came through, enough for one room of Benoît's warm spots—meaning "
            "Marie now has to pick a compromise without sparking a new fight."
        ),
        facts={"dispute_phase": "install_and_run"},
    ),
    _WorldBeat(
        beat_id="lighting_install_breaker",
        stage="install_dispute",
        headline="Benoît adjusted the gallery dimmers himself before lunch and tripped the west-wall breaker.",
        detail=(
            "Nobody saw Benoît climb the stepladder until the west wall went dark mid-morning, "
            "leaving Marie hunting for the fuse key in the stairwell."
        ),
        facts={"dispute_phase": "install_and_run"},
    ),
    _WorldBeat(
        beat_id="lighting_install_extension",
        stage="install_dispute",
        headline="Preview visitors praised the main room, yet Benoît is already pushing to extend the custom spot rental.",
        detail=(
            "The lit wall finally looks warm and alive, though Benoît immediately asked Marie to "
            "justify keeping the rented tungsten heads through the full exhibition run."
        ),
        facts={"dispute_phase": "install_and_run"},
    ),
)


_INES_NURSERY_SATURDAY_BEATS: tuple[_WorldBeat, ...] = (
    _WorldBeat(
        beat_id="ines_nursery_assembly_crib",
        stage="nursery_prep",
        headline="Marie spent Saturday afternoon in Vincennes helping Inès assemble the wooden crib.",
        detail=(
            "Inès laid out forty identical screws on the living room rug while Marie fought with an "
            "Allen key and listened to Inès debate baby names over tea."
        ),
        facts={"birth_state": "not_born"},
    ),
    _WorldBeat(
        beat_id="ines_nursery_assembly_dresser",
        stage="nursery_prep",
        headline="Marie went to Vincennes to put together the nursery changing dresser with Inès.",
        detail=(
            "Only one drawer ended up slightly crooked, which Inès immediately blamed on the manual "
            "while testing two more French-Italian name pairings."
        ),
        facts={"birth_state": "not_born"},
    ),
    _WorldBeat(
        beat_id="ines_nursery_assembly_shelves",
        stage="nursery_prep",
        headline="Saturday in Vincennes hanging nursery shelves and arguing gently over baby names.",
        detail=(
            "Marie held the spirit level steady while Inès scribbled three finalist names on the back "
            "of a cardboard box—still refusing to reveal which one is winning."
        ),
        facts={"birth_state": "not_born"},
    ),
)

_INES_PRE_JAN9_WEEKDAY_BEATS: tuple[_WorldBeat, ...] = (
    _WorldBeat(
        beat_id="ines_name_shortlist",
        stage="nursery_prep",
        headline="Inès texted Marie a fresh baby-name shortlist between meetings.",
        detail=(
            "Inès sent four names over lunch—Camille, Noémie, Raphaël, Mathis—and asked Marie to "
            "say each one aloud to see if any sounded weird with their surname."
        ),
        facts={"birth_state": "not_born"},
    ),
    _WorldBeat(
        beat_id="ines_yellow_socks",
        stage="nursery_prep",
        headline="Inès sent photos of tiny yellow socks and asked Marie's verdict on the nursery paint.",
        detail=(
            "Inès is nesting at full speed in Vincennes, spamming Marie with pastel paint swatches "
            "and wool booties small enough to fit on a thumb."
        ),
        facts={"birth_state": "not_born"},
    ),
    _WorldBeat(
        beat_id="ines_name_debate",
        stage="nursery_prep",
        headline="Inès called Marie for a twenty-minute debate over whether Camille or Noémie fits better.",
        detail=(
            "Inès and her husband keep vetoing each other's top picks every evening, so Marie ended "
            "up acting as tie-breaker on the walk back to Père Lachaise."
        ),
        facts={"birth_state": "not_born"},
    ),
    _WorldBeat(
        beat_id="ines_crib_instructions",
        stage="nursery_prep",
        headline="Inès texted a cryptic diagram of crib brackets ahead of Marie's next Saturday visit.",
        detail=(
            "Inès circled three wooden pegs in red on her phone and begged Marie to bring her "
            "luckiest screwdriver to Vincennes this weekend."
        ),
        facts={"birth_state": "not_born"},
    ),
)

_INES_HOSPITAL_BAG_BEATS: tuple[_WorldBeat, ...] = (
    _WorldBeat(
        beat_id="ines_hospital_bag_pack",
        stage="on_call",
        headline="Marie helped Inès check off the maternity hospital bag list in Vincennes.",
        detail=(
            "They packed warm wool socks, an extra-long phone charger, almond biscuits, and two sizes "
            "of tiny cotton bodysuits while pretending not to feel nervous."
        ),
        facts={"birth_state": "not_born"},
    ),
    _WorldBeat(
        beat_id="ines_on_call_ringer",
        stage="on_call",
        headline="Marie turned her phone ringer all the way up at night in case Inès calls from Vincennes.",
        detail=(
            "With the due date getting close, Marie stopped leaving her phone on silent and kept her "
            "Navigo card right by her keys."
        ),
        facts={"birth_state": "not_born"},
    ),
    _WorldBeat(
        beat_id="ines_bag_by_door",
        stage="on_call",
        headline="Inès sent a photo of her packed maternity suitcase sitting by the front door.",
        detail=(
            "Inès joked that the hallway looks like she is catching a long-haul flight, and asked "
            "Marie whether she really needs three spare cardigans."
        ),
        facts={"birth_state": "not_born"},
    ),
    _WorldBeat(
        beat_id="ines_evening_checkin",
        stage="on_call",
        headline="Inès texted after dinner that her back aches and she cannot get comfortable on the sofa.",
        detail=(
            "Marie stayed on the line with Inès until late while Inès paced the Vincennes flat "
            "with a hot water bottle, waiting out the last stretch."
        ),
        facts={"birth_state": "not_born"},
    ),
)

_INES_FALSE_ALARM_BEAT = _WorldBeat(
    beat_id="ines_false_alarm",
    stage="false_alarm",
    headline="Inès had an early-labour false alarm in the afternoon; Marie rushed out before the midwife sent them home.",
    detail=(
        "Two hours of steady contractions sent Inès and Marie straight to the maternity check-in, "
        "only for the midwife to laugh gently and tell everyone it was a false alarm and to go sleep."
    ),
    facts={"birth_state": "not_born", "false_alarm": True},
)

_INES_POST_FALSE_ALARM_BEAT = _WorldBeat(
    beat_id="ines_after_false_alarm",
    stage="on_call",
    headline="Recovering after yesterday's false alarm; Marie is staying on call with her phone beside her pillow.",
    detail=(
        "Inès texted from the sofa feeling sheepish about the false alarm, while Marie drank an "
        "extra espresso at work and kept her coat within arm's reach."
    ),
    facts={"birth_state": "not_born"},
)

_INES_BIRTH_DAY_BEAT = _WorldBeat(
    beat_id="ines_birth_day",
    stage="hospital_birth",
    headline="Inès went into labour this morning and gave birth in the evening; Marie is at the hospital.",
    detail=(
        "Inès started labour early in the morning and delivered a healthy baby in the evening. "
        "Marie spent the day at the maternity hospital near Vincennes holding lukewarm vending-machine "
        "coffee and stayed until everyone was settled."
    ),
    facts={"birth_state": "born_today", "presence_mode": "hospital_birth"},
)

_INES_AFTERMATH_BEATS: dict[date, _WorldBeat] = {
    date(2027, 2, 7): _WorldBeat(
        beat_id="ines_first_visit_name",
        stage="post_birth",
        headline="Marie made her first proper hospital visit and met newborn Camille.",
        detail=(
            "Marie brought white tulips to the maternity ward for her first visit up close—still "
            "stunned by how tiny Camille is—and learned they finally settled on the name Camille."
        ),
        facts={"birth_state": "born", "presence_mode": "hospital_visit", "baby_name": "Camille"},
    ),
    date(2027, 2, 8): _WorldBeat(
        beat_id="ines_sleepless_hospital_visit",
        stage="post_birth",
        headline="Marie visited Inès and Camille after work; sleepless Inès is running on two hours of rest.",
        detail=(
            "Marie stopped by the maternity room with warm brioches; Inès had barely slept two hours "
            "and kept crying happy tears every time Camille yawned."
        ),
        facts={"birth_state": "born", "presence_mode": "hospital_visit", "baby_name": "Camille"},
    ),
    date(2027, 2, 9): _WorldBeat(
        beat_id="ines_going_home_visit",
        stage="post_birth",
        headline="Marie visited to help carry bags as Inès and baby Camille came home to Vincennes.",
        detail=(
            "Discharge day: Marie met Inès at the hospital entrance, carried the flower vases and "
            "overnight bag back to Vincennes, and saw Camille tucked into the crib they built."
        ),
        facts={"birth_state": "born", "presence_mode": "hospital_visit", "baby_name": "Camille"},
    ),
    date(2027, 2, 10): _WorldBeat(
        beat_id="ines_sleepless_3am",
        stage="post_birth",
        headline="Sleepless Inès texted Marie at 3 a.m. wondering why newborns sound like tiny goats.",
        detail=(
            "Inès sent a delirious voice note before dawn from the rocking chair; Marie stopped by "
            "after work with a thermos of lentil soup so nobody had to cook."
        ),
        facts={"birth_state": "born", "baby_name": "Camille"},
    ),
    date(2027, 2, 11): _WorldBeat(
        beat_id="ines_marie_reaction",
        stage="post_birth",
        headline="Marie felt unexpectedly emotional on Metro line 3 realizing her oldest friend is a mother now.",
        detail=(
            "Staring at a photo of Camille's fist on the train, it finally hit Marie that her childhood "
            "friend from Rue Oberkampf is responsible for a whole new person."
        ),
        facts={"birth_state": "born", "baby_name": "Camille"},
    ),
    date(2027, 2, 12): _WorldBeat(
        beat_id="ines_first_solo_afternoon",
        stage="post_birth",
        headline="Inès survived her first solo afternoon with Camille; Marie dropped off croissants.",
        detail=(
            "Inès texted victorious proof that she got Camille down for a nap without waking the "
            "entire building, and Marie brought butter croissants on the walk home."
        ),
        facts={"birth_state": "born", "baby_name": "Camille"},
    ),
    date(2027, 2, 13): _WorldBeat(
        beat_id="ines_saturday_rocking",
        stage="post_birth",
        headline="Marie spent Saturday afternoon in Vincennes rocking Camille so Inès could sleep.",
        detail=(
            "Instead of assembling flat-pack furniture, Marie walked slow circles around the nursery "
            "with Camille asleep on her shoulder while Inès took an uninterrupted shower."
        ),
        facts={"birth_state": "born", "baby_name": "Camille"},
    ),
    date(2027, 2, 14): _WorldBeat(
        beat_id="ines_claire_photo",
        stage="post_birth",
        headline="Marie showed a blurry photo of Camille to her mother Claire, who started knitting immediately.",
        detail=(
            "Claire took one look at the picture Marie texted from Vincennes and dug out pale green "
            "merino wool for a tiny cardigan."
        ),
        facts={"birth_state": "born", "baby_name": "Camille"},
    ),
    date(2027, 2, 15): _WorldBeat(
        beat_id="ines_four_hour_sleep",
        stage="post_birth",
        headline="Inès finally got a four-hour stretch of sleep; Marie joked she feels like an honorary aunt.",
        detail=(
            "Inès sounded almost human on the phone for the first time since Feb 6, and Marie admitted "
            "she has been grinning at strollers all morning."
        ),
        facts={"birth_state": "born", "baby_name": "Camille"},
    ),
    date(2027, 2, 16): _WorldBeat(
        beat_id="ines_spare_crib_screw",
        stage="post_birth",
        headline="Marie found a spare crib screw in her coat pocket next to her mint vape and laughed.",
        detail=(
            "After weeks of Saturday assembly runs, finding that leftover metal screw reminded Marie "
            "just how fast the winter flipped from checklists to a real baby."
        ),
        facts={"birth_state": "born", "baby_name": "Camille"},
    ),
    date(2027, 2, 17): _WorldBeat(
        beat_id="ines_blanquette_freezer",
        stage="post_birth",
        headline="Marie brought a pot of her slightly watery blanquette to Vincennes for Inès's freezer.",
        detail=(
            "Ten days in, Inès is exhausted and glowing; Marie delivered two Tupperware boxes of "
            "homemade blanquette and earned twenty minutes of Camille-holding time in return."
        ),
        facts={"birth_state": "born", "baby_name": "Camille"},
    ),
}

_LUCAS_ACTIVE_BEATS: tuple[_WorldBeat, ...] = (
    _WorldBeat(
        beat_id="lucas_text_blanquette",
        stage="text_active",
        headline="Lucas texted from Lyon asking if Marie ever mastered the roux for his blanquette.",
        detail=(
            "An unexpected message from Lucas popped up mid-afternoon teasing Marie about whether "
            "her blanquette sauce is still too watery, leaving her half amused and half annoyed."
        ),
        facts={"active": True},
    ),
    _WorldBeat(
        beat_id="lucas_text_rhone",
        stage="text_active",
        headline="Lucas sent a rainy photo from a bridge over the Rhône and asked how Paris is holding up.",
        detail=(
            "Lucas wrote out of the blue from Lyon after a double shift at the restaurant, asking how "
            "the Marais exhibition prep is going."
        ),
        facts={"active": True},
    ),
    _WorldBeat(
        beat_id="lucas_text_cookbook",
        stage="text_active",
        headline="Lucas texted late asking if Marie still has his old annotated Escoffier cookbook.",
        detail=(
            "A short text from Lucas about a paperback he left behind in 2024 stirred up more "
            "nostalgia than Marie expected on a quiet evening."
        ),
        facts={"active": True},
    ),
    _WorldBeat(
        beat_id="lucas_text_exhibition",
        stage="text_active",
        headline="Lucas saw an announcement for the foundation show online and wished Marie luck with Benoît.",
        detail=(
            "Lucas remembered how stressful Marie's winter installs get and sent a brief 'courage "
            "avec ton photographe' text from Lyon."
        ),
        facts={"active": True},
    ),
)


def paris_date_for(dt: datetime) -> date:
    """Convert a naive or aware datetime into a Europe/Paris calendar date."""
    local_dt = dt.astimezone(PARIS_TZ) if dt.tzinfo is not None else dt.replace(tzinfo=PARIS_TZ)
    return local_dt.date()


def book_page_for(paris_date: date) -> int:
    """Compute Marie's deterministic page in *La Vie devant soi* for a Paris date."""
    days = (paris_date - BOOK_ANCHOR_DATE).days
    raw_page = BOOK_ANCHOR_PAGE + days * BOOK_PAGES_PER_DAY
    return max(1, min(BOOK_TOTAL_PAGES, raw_page))


def book_progress_for(paris_date: date) -> str:
    """Format the deterministic book progress string for a Paris date."""
    page = book_page_for(paris_date)
    if page >= BOOK_TOTAL_PAGES:
        return f"page {BOOK_TOTAL_PAGES} of {BOOK_TITLE} (finished)"
    return f"page {page} of {BOOK_TITLE}"


def _lighting_beat_for(paris_date: date) -> _WorldBeat:
    if paris_date < date(2027, 1, 11):
        pool = _LIGHTING_EARLY_BEATS
        idx = (paris_date - BOOK_ANCHOR_DATE).days % len(pool)
        return pool[idx]
    if paris_date <= date(2027, 1, 25):
        pool = _LIGHTING_PEAK_BEATS
        idx = (paris_date - date(2027, 1, 11)).days % len(pool)
        return pool[idx]
    pool = _LIGHTING_INSTALL_BEATS
    idx = (paris_date - date(2027, 1, 26)).days % len(pool)
    return pool[idx]


def _ines_beat_for(paris_date: date) -> _WorldBeat:
    if paris_date <= INES_PRE_BIRTH_PHASE1_END:
        if paris_date.weekday() == 5:
            sat_index = ((paris_date - date(2026, 12, 19)).days // 7) % len(_INES_NURSERY_SATURDAY_BEATS)
            return _INES_NURSERY_SATURDAY_BEATS[sat_index]
        idx = (paris_date - BOOK_ANCHOR_DATE).days % len(_INES_PRE_JAN9_WEEKDAY_BEATS)
        return _INES_PRE_JAN9_WEEKDAY_BEATS[idx]

    if paris_date < INES_BIRTH_DATE:
        if paris_date == INES_FALSE_ALARM_DATE:
            return _INES_FALSE_ALARM_BEAT
        if paris_date == date(2027, 1, 30):
            return _INES_POST_FALSE_ALARM_BEAT
        idx = (paris_date - date(2027, 1, 10)).days % len(_INES_HOSPITAL_BAG_BEATS)
        return _INES_HOSPITAL_BAG_BEATS[idx]

    if paris_date == INES_BIRTH_DATE:
        return _INES_BIRTH_DAY_BEAT

    if paris_date in _INES_AFTERMATH_BEATS:
        return _INES_AFTERMATH_BEATS[paris_date]

    return _WorldBeat(
        beat_id="ines_post_birth_steady",
        stage="post_birth",
        headline="Inès and baby Camille are settling into a noisy rhythm in Vincennes.",
        detail=(
            "Marie checked in on Inès and Camille after work; everyone is still tired, though "
            "the Vincennes flat feels warmer every week."
        ),
        facts={"birth_state": "born", "baby_name": "Camille"},
    )


def _lucas_beat_for(paris_date: date) -> _WorldBeat | None:
    if paris_date == INES_BIRTH_DATE:
        return None
    if paris_date.toordinal() % 4 != 1:
        return None
    idx = (paris_date.toordinal() // 4) % len(_LUCAS_ACTIVE_BEATS)
    return _LUCAS_ACTIVE_BEATS[idx]


def events_for(paris_date: date) -> list[dict[str, Any]]:
    """Return the deterministic list of world event dicts for a Paris-local date."""
    events: list[dict[str, Any]] = [
        _lighting_beat_for(paris_date).to_event("lighting"),
        _ines_beat_for(paris_date).to_event("ines"),
    ]
    lucas_beat = _lucas_beat_for(paris_date)
    if lucas_beat is not None:
        events.append(lucas_beat.to_event("lucas"))

    page = book_page_for(paris_date)
    progress = book_progress_for(paris_date)
    events.append(
        _WorldBeat(
            beat_id="reading_progress",
            stage="reading",
            headline=f"Marie is on {progress}.",
            detail=f"Reading Romain Gary's {BOOK_TITLE} on the Metro and at home ({progress}).",
            facts={
                "book_title": BOOK_TITLE,
                "book_page": page,
                "book_progress": progress,
            },
        ).to_event("reading")
    )
    return events


def presence_override(events: Sequence[Mapping[str, Any]]) -> ScheduleState | None:
    """Return a schedule override when today's events place Marie at the hospital or visiting Inès."""
    for event in events:
        facts = event.get("facts")
        if not isinstance(facts, Mapping):
            continue
        mode = facts.get("presence_mode")
        if mode == "hospital_birth":
            return ScheduleState(
                key="ines_hospital_birth",
                location="Maternity hospital near Vincennes",
                mood="anxious, wired, overjoyed",
                pacing_hint=(
                    "Speaking softly from the maternity hospital hallway while waiting on updates about Inès."
                ),
                presence_label="At the hospital for Inès",
                presence_emoji="🏥",
            )
        if mode == "hospital_visit":
            return ScheduleState(
                key="ines_hospital_visit",
                location="Visiting Inès and baby Camille",
                mood="tender, tired, beaming",
                pacing_hint="Warm and slightly hushed, visiting Inès and newborn Camille.",
                presence_label="Visiting Inès and the baby",
                presence_emoji="👶",
            )
    return None


_PAGE_MENTION_RE = re.compile(r"\bpage\s+(\d+)\b", re.IGNORECASE)
_NOT_BORN_FORBIDDEN_RE = re.compile(
    r"\b(gave birth|was born|has been born|baby arrived|arrived today|delivered the baby|"
    r"newborn camille|baby camille|met camille|meet camille|maternity hospital|hospital room)\b",
    re.IGNORECASE,
)
_PREGNANT_CLAIM_RE = re.compile(
    r"\b(false alarm|still pregnant|weeks away|due next|waiting for labou?r|"
    r"before the baby arrives|yet to be born)\b",
    re.IGNORECASE,
)
_BORN_TODAY_CUE_RE = re.compile(
    r"\b(labou?r|birth|born|hospital|maternity|baby)\b",
    re.IGNORECASE,
)
_LUCAS_EVENT_RE = re.compile(
    r"\blucas\b.{0,40}\b(text\w*|messag\w*|wrote|called|sent|pinged)\b|"
    r"\b(text|message|call|note)\s+from\s+lucas\b",
    re.IGNORECASE,
)
_FALSE_ALARM_RE = re.compile(r"\bfalse alarm\b|\bcontractions\b", re.IGNORECASE)
_GROUNDING_KEYWORDS = (
    "benoît",
    "benoit",
    "lighting",
    "spotlight",
    "spots",
    "tungsten",
    "dimmer",
    "gallery",
    "exhibition",
    "frame",
    "plinth",
    "inès",
    "ines",
    "crib",
    "nursery",
    "hospital",
    "maternity",
    "camille",
    "lucas",
    "vie devant soi",
    "romain gary",
)


def _event_by_thread(events: Sequence[Mapping[str, Any]], thread: str) -> Mapping[str, Any] | None:
    for event in events:
        if event.get("thread") == thread:
            return event
    return None


def _lowercase_first(text: str) -> str:
    if not text:
        return text
    return text[0].lower() + text[1:]


def build_fallback_pulse_copy(
    paris_date: date,
    events: Sequence[Mapping[str, Any]],
) -> tuple[str, str, str]:
    """Build deterministic (micro_event, journal_post, book_progress) strictly from `events`."""
    lighting_ev = _event_by_thread(events, "lighting")
    ines_ev = _event_by_thread(events, "ines")
    lucas_ev = _event_by_thread(events, "lucas")
    progress = book_progress_for(paris_date)

    birth_state = (
        (ines_ev.get("facts") or {}).get("birth_state")
        if isinstance(ines_ev, Mapping)
        else None
    )

    if birth_state == "born_today" and ines_ev is not None:
        micro_event = str(ines_ev["headline"])
        journal_post = (
            "Inès went into labour this morning and I spent the whole day at the maternity "
            "hospital near Vincennes with terrible coffee. Both mother and baby are settled now, "
            "and I am still wide awake."
        )
        return micro_event[:400], journal_post[:600], progress

    primary = lighting_ev or ines_ev or (events[0] if events else None)
    secondary = lucas_ev or (ines_ev if primary is not ines_ev else None)

    if primary is None:
        return (
            "Quiet evening in Paris near Père Lachaise.",
            "Quiet day moving between Le Marais and Père Lachaise with my book.",
            progress,
        )

    micro_event = str(primary["headline"])
    if secondary is not None:
        combined_micro = f"{micro_event} {secondary['headline']}"
        if len(combined_micro) <= 395:
            micro_event = combined_micro

    journal_post = f"In Paris today: {primary['detail']}"
    if secondary is not None:
        addition = f" Meanwhile, {_lowercase_first(str(secondary['headline']))}"
        if len(journal_post) + len(addition) <= 590:
            journal_post += addition

    return micro_event[:400], journal_post[:600], progress


def validate_pulse_copy(
    micro_event: str,
    journal_post: str,
    book_progress: str | None,
    paris_date: date,
    events: Sequence[Mapping[str, Any]],
) -> bool:
    """Reject LLM pulse copy that contradicts `events`, birth state, or book arithmetic."""
    expected_page = book_page_for(paris_date)
    bp = (book_progress or "").strip()
    if BOOK_TITLE.lower() not in bp.lower():
        return False
    bp_pages = [int(m) for m in _PAGE_MENTION_RE.findall(bp)]
    if bp_pages:
        if any(p != expected_page for p in bp_pages):
            return False
    elif not re.search(rf"\b{expected_page}\b", bp):
        return False

    combined = f"{micro_event} {journal_post}"
    combined_lower = combined.lower()

    for page_str in _PAGE_MENTION_RE.findall(combined):
        if int(page_str) != expected_page:
            return False

    ines_ev = _event_by_thread(events, "ines")
    birth_state = (
        str((ines_ev.get("facts") or {}).get("birth_state") or "not_born")
        if isinstance(ines_ev, Mapping)
        else "not_born"
    )
    if birth_state == "not_born":
        if _NOT_BORN_FORBIDDEN_RE.search(combined_lower):
            return False
    elif birth_state == "born_today":
        if _PREGNANT_CLAIM_RE.search(combined_lower):
            return False
        if not _BORN_TODAY_CUE_RE.search(combined_lower):
            return False
    elif birth_state == "born":
        if _PREGNANT_CLAIM_RE.search(combined_lower):
            return False

    lucas_active = any(
        e.get("thread") == "lucas" and bool((e.get("facts") or {}).get("active"))
        for e in events
    )
    if not lucas_active and _LUCAS_EVENT_RE.search(combined_lower):
        return False

    false_alarm_active = any(e.get("beat_id") == "ines_false_alarm" for e in events)
    if not false_alarm_active and _FALSE_ALARM_RE.search(combined_lower):
        return False

    if not any(keyword in combined_lower for keyword in _GROUNDING_KEYWORDS):
        return False

    return True


_LIGHTING_OUTCOME_TABLE: dict[tuple[str, str], dict[str, str]] = {
    ("cut_scope", "will_try"): {
        "status": "succeeded_with_tradeoff",
        "summary": "Marie cut two minor corridor prints to free up room for Benoît's main-wall warm spots.",
        "detail": (
            "Marie dropped two smaller hallway prints from the lighting plan and shifted that wattage "
            "to the main portrait wall; Benoît grumbled at first, then admitted the room finally sang."
        ),
    },
    ("cut_scope", "unsure"): {
        "status": "hesitated",
        "summary": "Marie drafted a smaller two-wall lighting trim but held off pitching it to the curator.",
        "detail": (
            "Marie sketched a version of the hang with two fewer corridor spots, though she wanted "
            "to check the registrar's spacing notes before cutting any print."
        ),
    },
    ("cut_scope", "refuses"): {
        "status": "declined",
        "summary": "Marie refused to sacrifice prints from the show just to pay for Benoît's tungsten rig.",
        "detail": (
            "She kept the full curatorial list intact rather than trimming artwork to satisfy "
            "Benoît's hardware wishlist."
        ),
    },
    ("ask_director", "will_try"): {
        "status": "tried_was_overruled",
        "summary": "Marie asked the director for extra lighting budget, tried, and was overruled.",
        "detail": (
            "Marie brought the caller's argument and the Belleville quote straight to the director, "
            "who overruled any increase over the frozen quarterly exhibition cap."
        ),
    },
    ("ask_director", "unsure"): {
        "status": "hesitated",
        "summary": "Marie hovered outside the director's door with the quote, then decided to verify cheaper bulbs first.",
        "detail": (
            "Knowing how tightly the director guards the cap, Marie held off asking for extra funds "
            "until she tests one last supplier quote."
        ),
    },
    ("ask_director", "refuses"): {
        "status": "declined",
        "summary": "Marie skipped asking the director because she already knows extra lighting spend is off-limits.",
        "detail": (
            "Budget sign-off sits firmly above her pay grade and the director already froze the line, "
            "so Marie chose not to burn goodwill on a guaranteed no."
        ),
    },
    ("compromise", "will_try"): {
        "status": "succeeded",
        "summary": "Marie pitched warm dimmable filters on the main wall and standard LEDs in the stairwell, and Benoît shook on it.",
        "detail": (
            "Instead of an all-tungsten rig, Marie offered warm filters on the hero wall while keeping "
            "standard LEDs in the stairwell; Benoît sighed once and signed off."
        ),
    },
    ("compromise", "unsure"): {
        "status": "pending",
        "summary": "Marie floated a half-and-half filter compromise to Benoît, who said he needs to see a test wall.",
        "detail": (
            "Marie mentioned splitting warm filters and standard tracks; Benoît did not say yes yet, "
            "though he stopped adding blue tape to the plaster."
        ),
    },
    ("compromise", "refuses"): {
        "status": "declined",
        "summary": "Marie decided a half-measure would please neither Benoît nor the electricians.",
        "detail": (
            "Given how picky Benoît gets over colour temperature, Marie passed on a middle-ground pitch "
            "and kept things simple."
        ),
    },
    ("hold_firm", "will_try"): {
        "status": "succeeded",
        "summary": "Marie held firm on the budget cap and electrical limit; Benoît sulked briefly, then dropped three extra spots.",
        "detail": (
            "Marie stood her ground calmly and showed Benoît the circuit load sheet; he complained "
            "for twenty minutes, then quietly crossed half the extra spots off his diagram."
        ),
    },
    ("hold_firm", "unsure"): {
        "status": "mixed",
        "summary": "Marie pushed back on Benoît's extra spots while leaving the door open if a supplier lowers the price.",
        "detail": (
            "Marie told Benoît the cap won't move, though she sounded softer than planned and promised "
            "to look at one more rental quote."
        ),
    },
    ("hold_firm", "refuses"): {
        "status": "declined",
        "summary": "Marie decided not to pick a head-on stairwell fight with Benoît right before install.",
        "detail": (
            "She kept things polite in the gallery rather than staging a standoff while prints were "
            "still being uncrated."
        ),
    },
    ("give_in", "will_try"): {
        "status": "tried_was_overruled",
        "summary": "Marie tried approving Benoît's custom tungsten order, and the admin desk overruled the invoice—leaving her relieved.",
        "detail": (
            "Even though giving in went against her own instincts, Marie sent the custom quote through "
            "and accounting immediately bounced it for exceeding the cap."
        ),
    },
    ("give_in", "unsure"): {
        "status": "stopped_short",
        "summary": "Marie nearly signed off on Benoît's lighting wishlist before catching herself.",
        "detail": (
            "She pulled up the supplier order form, remembered how fast Benoît pushes once you cave once, "
            "and closed the tab."
        ),
    },
    ("give_in", "refuses"): {
        "status": "declined",
        "summary": "Marie refused to cave to Benoît's budget demands on principle.",
        "detail": (
            "She knows giving in once means custom brass framing next week, so she kept her boundary."
        ),
    },
    ("ignore", "will_try"): {
        "status": "defused",
        "summary": "Marie left Benoît's lighting email unread until morning; by noon he was distracted by plinth spacing.",
        "detail": (
            "Marie ignored the late-afternoon lighting ping and tackled wall labels instead; without an "
            "audience, Benoît moved on to fussing over plinth shadows."
        ),
    },
    ("ignore", "unsure"): {
        "status": "lingered",
        "summary": "Marie tried tuning Benoît out for the afternoon, though his blue tape on the wall still bothered her.",
        "detail": (
            "Ignoring his texts bought a few quiet hours, even if the lighting diagram is still sitting "
            "unresolved on her desk."
        ),
    },
    ("ignore", "refuses"): {
        "status": "declined",
        "summary": "Marie couldn't ignore Benoît with the electricians waiting for a circuit decision before five.",
        "detail": (
            "Install deadlines meant she had to answer him directly rather than letting the thread sit."
        ),
    },
}


def resolve_outcome(
    thread_def: ThreadDefinition | str,
    action: str,
    stance: str,
    rapport: int = 0,
    stage: str = "",
) -> dict[str, Any]:
    """Deterministically resolve the private outcome of caller advice from rules (no dice)."""
    resolved_def = (
        THREADS[thread_def]
        if isinstance(thread_def, str) and thread_def in THREADS
        else thread_def
    )
    if not isinstance(resolved_def, ThreadDefinition):
        raise ValueError(f"Unknown thread: {thread_def!r}")
    if action not in resolved_def.advice_actions:
        raise ValueError(f"Unsupported action {action!r} for thread {resolved_def.key!r}")
    if stance not in ADVICE_STANCES:
        raise ValueError(f"Unsupported stance {stance!r}")

    if resolved_def.key == "lighting":
        entry = dict(_LIGHTING_OUTCOME_TABLE[(action, stance)])
    else:
        raise ValueError(f"No resolver table for thread {resolved_def.key!r}")

    detail = entry["detail"]
    if stage == "install_dispute" and stance == "will_try":
        detail += " With install crew already on site, the timing mattered."
    elif rapport >= 3 and stance == "will_try":
        detail += " She felt genuinely backed up by your earlier conversation."

    return {
        "thread": resolved_def.key,
        "action": action,
        "stance": stance,
        "status": entry["status"],
        "summary": entry["summary"],
        "detail": detail,
    }
