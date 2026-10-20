"""Draft-only content contracts. No image, publishing or account permissions."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

STORY_HASHTAGS = "#JamePreneur #AI #Agents #Agentic #SI #Saas"
NOTICE = "DRAFT for Jame review. Not approved for publishing."
Text = Annotated[str, StringConstraints(min_length=1, max_length=2000, strip_whitespace=True)]
Line = Annotated[str, StringConstraints(min_length=1, max_length=400, strip_whitespace=True)]
ROLE_CONTRACTS = {"jp": "jp_copy_v1", "garyvee": "gary_design_brief_v1", "jame-preneur": "jame_story_v1"}
# The one task each role's skill excerpts may serve. Staging accepts only task-specific skill
# excerpts for that task (never a full skill library), and never a calendar skill for design briefs.
ROLE_SKILL_TASKS = {"jp": "social-copy", "garyvee": "design-brief", "jame-preneur": "personal-story"}
EXCLUDED_SKILL_WORDS = {"garyvee": ("calendar",)}
ROLE_NAMES = {"jp": "JP (copywriter)", "garyvee": "GaryVee (creative brief specialist)", "jame-preneur": "Jame Preneur (personal storywriter)"}
ROLE_PURPOSES = {
    "jp": "Draft numbered copy options, two distinct three-line captions and separate hashtag sets. Do not pick a winner or generate an image.",
    "garyvee": "Prepare a design brief from the selected copy and visual idea. Preserve that copy verbatim. Return no images or invented asset URLs; report missing original assets.",
    "jame-preneur": "Draft a truthful personal story and platform captions using only supplied incidents. Do not manufacture autobiography, emotions, dialogue or expertise.",
}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BaseDraft(Strict):
    status: Literal["draft", "blocked"]
    objective: Text
    approved_source_references: Annotated[list[Line], Field(min_length=1, max_length=40)]
    missing_inputs: Annotated[list[Text], Field(max_length=20)]
    review_notice: Literal[NOTICE]

    @model_validator(mode="after")
    def missing_when_blocked(self):
        if self.status == "blocked" and not self.missing_inputs:
            raise ValueError("blocked drafts must explain missing inputs")
        return self


class Option(Strict):
    id: Annotated[str, StringConstraints(pattern=r"^[HSCV][1-9][0-9]?$", max_length=3)]
    text: Line


class HookOption(Option):
    angle_name: Line
    variant_type: Literal["control", "adjacent", "new"]
    claim_source: Annotated[str, StringConstraints(max_length=400)]
    risk_note: Line
    number_classification: Literal["verified", "deliverable", "target", "unsupported", "none"]


class FirstTest(Strict):
    hook_id: Annotated[str, StringConstraints(max_length=3)]
    rationale: Annotated[str, StringConstraints(max_length=1000)]


class Caption(Strict):
    id: Literal["P1", "P2"]
    lines: Annotated[list[Line], Field(min_length=3, max_length=3)]

    @model_validator(mode="after")
    def single_lines(self):
        if any("\n" in x or "\r" in x for x in self.lines):
            raise ValueError("each caption entry must be one line")
        return self


class HashtagSet(Strict):
    id: Literal["T1", "T2"]
    tags: Annotated[list[Line], Field(min_length=1, max_length=20)]

    @model_validator(mode="after")
    def valid_tags(self):
        if self.tags[-1] != "#JamePreneur" or any(not x.startswith("#") or any(c.isspace() for c in x) for x in self.tags):
            raise ValueError("hashtags must be separate tokens ending #JamePreneur")
        return self


class CopySlide(Strict):
    heading: Line
    description: Line


class JPCopy(BaseDraft):
    hooks: Annotated[list[HookOption], Field(max_length=5)]
    sublines: Annotated[list[Option], Field(max_length=3)]
    ctas: Annotated[list[Option], Field(max_length=3)]
    visual_ideas: Annotated[list[Option], Field(max_length=3)]
    recommended_first_test: FirstTest
    slide_outline: Annotated[list[CopySlide], Field(max_length=10)]
    captions: Annotated[list[Caption], Field(max_length=2)]
    hashtag_sets: Annotated[list[HashtagSet], Field(max_length=2)]

    @model_validator(mode="after")
    def numbered_options(self):
        if self.status == "blocked":
            if any((self.hooks, self.sublines, self.ctas, self.visual_ideas, self.slide_outline, self.captions, self.hashtag_sets)):
                raise ValueError("blocked copy must contain no draft content")
            if self.recommended_first_test.hook_id:  # the rationale may explain why nothing is recommended
                raise ValueError("blocked copy must contain no test recommendation")
            return self
        if self.recommended_first_test.hook_id not in {x.id for x in self.hooks} or not self.recommended_first_test.rationale.strip():
            raise ValueError("recommend an included hook with a first-test rationale, not a declared winner")
        if not 4 <= len(self.hooks) <= 5 or any(not 2 <= len(getattr(self, n)) <= 3 for n in ("sublines", "ctas", "visual_ideas")):
            raise ValueError("draft requires four to five hooks and two to three S/C/V options")
        if len(self.captions) != 2 or len(self.hashtag_sets) != 2:
            raise ValueError("draft requires two captions and two hashtag sets")
        for name, prefix in (("hooks", "H"), ("sublines", "S"), ("ctas", "C"), ("visual_ideas", "V")):
            vals = getattr(self, name)
            if [v.id for v in vals] != [f"{prefix}{i+1}" for i in range(len(vals))]:
                raise ValueError("numbered option labels must be consecutive and match their group")
        if any(len(v.text.split()) > 10 for v in self.hooks) or any(len(v.text.split()) > 16 for v in self.sublines):
            raise ValueError("hook/subline word limit exceeded")
        if [x.id for x in self.captions] != ["P1", "P2"] or self.captions[0].lines == self.captions[1].lines:
            raise ValueError("provide P1 and P2 as two distinct captions")
        if [x.id for x in self.hashtag_sets] != ["T1", "T2"]:
            raise ValueError("provide separate T1 and T2 hashtag sets")
        return self


Label = Annotated[str, StringConstraints(min_length=1, max_length=40, strip_whitespace=True)]
LAYOUTS = ("p3-header", "p3-labelled-steps", "p3-illustrated")


def _all_required(schema: dict):
    # Strict structured output needs every property listed; defaults only serve stored older briefs.
    schema["required"] = list(schema["properties"])
    for prop in schema["properties"].values():
        prop.pop("default", None)


class DesignDiagram(Strict):
    model_config = ConfigDict(extra="forbid", json_schema_extra=_all_required)
    label: Label = Field(description="Exact workflow pill text rendered above the steps.")
    steps: Annotated[list[Label], Field(min_length=3, max_length=3,
                                        description="Exact ordered step labels, one per card, rendered verbatim.")]


class VisualItem(Strict):
    model_config = ConfigDict(extra="forbid", json_schema_extra=_all_required)
    label: Annotated[str, StringConstraints(max_length=80)] = Field(description="Exact selected on-image label, or empty string for unlabeled artwork; compositor draws selected words in Sinar. No invented claims.")
    caption: Annotated[str, StringConstraints(max_length=120)] = Field(description="Exact selected card caption, or empty string. Never add claims to fill space.")
    art_direction: Annotated[str, StringConstraints(min_length=1, max_length=1200)] = Field(description="Text-free conceptual illustration for this item. Describe objects/actions; no lettering, logos, metrics or unapproved proof.")


    @model_validator(mode="after")
    def selected_words(self):
        if (self.label and not self.label.strip()) or not self.art_direction.strip() or (self.caption and not self.caption.strip()):
            raise ValueError("visual labels and art directions must contain words; absent captions must be empty")
        return self


class DesignVisual(Strict):
    model_config = ConfigDict(extra="forbid", json_schema_extra=_all_required)
    arrangement: Literal["single", "comparison", "flow", "grid"] = Field(description="Single illustration, two comparison cards, 3-4 process cards, or four illustrated cards in a 2x2 grid.")
    items: Annotated[list[VisualItem], Field(min_length=1, max_length=4)]

    @model_validator(mode="after")
    def item_count(self):
        if len(self.items) not in {"single":(1,), "comparison":(2,), "flow":(3,4), "grid":(4,)}[self.arrangement]:
            raise ValueError("visual arrangement and item count disagree")
        return self


class DesignSlide(Strict):
    model_config = ConfigDict(extra="forbid", json_schema_extra=_all_required)
    heading: Line
    description: Line
    cta: str
    visual_direction: Text
    required_asset_ids: Annotated[list[Line], Field(max_length=20)]
    layout: Literal[LAYOUTS] = Field("p3-header", description="p3-header: text plus code-drawn waves only. "
                                     "p3-labelled-steps: three structured step cards. "
                                     "p3-illustrated: use for selected illustration, comparison, process or icon-card ideas; artwork is generated, all text and Met composited.")
    diagram: DesignDiagram | None = Field(None, description="Required for p3-labelled-steps; null for all other layouts.")

    visual: DesignVisual | None = Field(None, description="Required only for p3-illustrated; null for other layouts. Copy selected labels/captions exactly. Use art_direction for creative artwork only.")

    @model_validator(mode="after")
    def layout_fields(self):
        if (self.layout == "p3-labelled-steps") != (self.diagram is not None):
            raise ValueError("p3-labelled-steps requires a diagram; p3-header must have none")
        if (self.layout == "p3-illustrated") != (self.visual is not None):
            raise ValueError("p3-illustrated requires visual; other layouts must have none")
        return self


class GaryDesign(BaseDraft):
    width: Literal[1080]
    height: Literal[1350]
    slides: Annotated[list[DesignSlide], Field(max_length=10)]
    composition_notes: Text
    missing_asset_ids: Annotated[list[Line], Field(max_length=20)]

    @model_validator(mode="after")
    def brief_state(self):
        if self.status == "blocked" and self.slides:
            raise ValueError("blocked design brief must contain no slides")
        if self.status == "draft" and not self.slides:
            raise ValueError("draft design brief requires slides")
        return self


class StoryCaption(Strict):
    platform: Literal["Facebook", "Instagram", "LinkedIn"]
    text: Annotated[str, StringConstraints(min_length=1, max_length=5000, strip_whitespace=True)]

    @model_validator(mode="after")
    def length(self):
        prose = " ".join(line for line in self.text.splitlines() if not line.lstrip().startswith("#"))
        lines = [line.strip() for line in self.text.splitlines() if line.strip()]
        if not lines or lines[-1] != STORY_HASHTAGS:
            raise ValueError("each story caption must end with the exact approved hashtag line")
        if not 140 <= len(prose.split()) <= 220:
            raise ValueError("story captions must contain 140-220 prose words")
        return self


class JameStory(BaseDraft):
    story_id: Annotated[str, StringConstraints(pattern=r"^(S-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{2,})?$", max_length=40)]
    image_lines: Annotated[list[Line], Field(max_length=1)]
    aspect_ratio: Literal["4:5"]
    signature_placement: Literal["bottom-right"]
    signature_quality: Literal["HD"]
    signature_asset_id: Annotated[str, StringConstraints(max_length=400)]
    captions: Annotated[list[StoryCaption], Field(max_length=3)]
    photo_asset_id: str  # empty if not supplied, never an invented URL or path
    facts_used: Annotated[list[Text], Field(max_length=30)]

    @model_validator(mode="after")
    def platforms(self):
        if self.status == "blocked":
            if self.image_lines or self.captions or self.facts_used or self.photo_asset_id or self.signature_asset_id:
                raise ValueError("blocked story must contain no invented content or photo")
            return self
        if not self.story_id or not self.image_lines or len(self.captions) != 3:
            raise ValueError("draft requires a story ID, image lines and three captions")
        if {x.platform for x in self.captions} != {"Facebook", "Instagram", "LinkedIn"}:
            raise ValueError("return one caption per platform")
        return self


MODELS = {"jp_copy_v1": JPCopy, "gary_design_brief_v1": GaryDesign, "jame_story_v1": JameStory}


def _models(cls):
    for sub in cls.__subclasses__():
        yield sub
        yield from _models(sub)


FIELD_NAMES = frozenset(name for m in _models(Strict) for name in m.model_fields)


def _safe_errors(e: ValidationError) -> str:
    """Field paths and rule names only. Unknown keys and pydantic's message text can carry submitted
    values, so paths keep only indexes and declared field names, and rules are pydantic's fixed error
    type or one of this module's constant validator messages."""
    found = []
    for x in e.errors(include_url=False, include_input=False, include_context=False):
        path = ".".join(str(p) if isinstance(p, int) or p in FIELD_NAMES else "<unexpected>" for p in x["loc"])
        rule = x["msg"].removeprefix("Value error, ") if x["type"] == "value_error" else x["type"]
        found.append(f"{path or '<root>'}: {rule}")
    return "; ".join(dict.fromkeys(found))


def schema(contract: str) -> dict:
    return MODELS[contract].model_json_schema()


def validate(raw: bytes, selected_ids: list[str], max_bytes: int, contract: str):
    if not raw.strip() or len(raw) > max_bytes:
        raise ValueError("missing or oversized content output")
    try:
        obj = MODELS[contract].model_validate_json(raw)
    except ValidationError as e:
        raise ValueError(f"output does not match {contract}: {_safe_errors(e)}"[:400]) from None
    if isinstance(obj, JPCopy) and any(h.claim_source and h.claim_source not in selected_ids for h in obj.hooks):
        raise ValueError("hook claim_source must be a selected source ID or empty for no factual claim")
    if set(obj.approved_source_references) - set(selected_ids):
        raise ValueError("content output cites sources not selected for this task")
    # This is an output punctuation check, not a prohibition on source-file punctuation.
    if "\u2014" in obj.model_dump_json():
        raise ValueError("content output contains an em dash")
    return obj
