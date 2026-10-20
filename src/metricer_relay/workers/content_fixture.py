"""Offline synthetic content fixtures; no provider calls or company facts."""
NOTICE = 'DRAFT for Jame review. Not approved for publishing.'

def fake_draft(role: str, ids: list[str]) -> dict:
    """Deterministic, explicitly synthetic fixtures for plumbing tests only."""
    common = {"status": "draft", "objective": "Synthetic content plumbing test", "approved_source_references": ids,
              "missing_inputs": ["Real approved task brief"], "review_notice": NOTICE}
    if role == "jp":
        options = lambda p, n: [{"id": f"{p}{i+1}", "text": f"Synthetic option {i+1}"} for i in range(n)]
        return {**common, "hooks": options("H", 4), "sublines": options("S", 2), "ctas": options("C", 2),
                "visual_ideas": options("V", 2), "slide_outline": [],
                "captions": [{"id": "P1", "lines": ["First idea", "Supporting context", "Next step"]},
                             {"id": "P2", "lines": ["Second idea", "A different opening", "A clear next step"]}],
                "hashtag_sets": [{"id": "T1", "tags": ["#Synthetic", "#JamePreneur"]},
                                 {"id": "T2", "tags": ["#Example", "#JamePreneur"]}]}
    if role == "garyvee":
        return {**common, "width": 1080, "height": 1350,
                "slides": [{"heading": "Selected synthetic heading", "description": "Selected synthetic description",
                            "cta": "", "visual_direction": "Use supplied synthetic reference only", "required_asset_ids": []}],
                "composition_notes": "Design brief only, no image produced", "missing_asset_ids": ["approved-font"]}
    body = " ".join(["This is a synthetic placeholder sentence for the story pipeline test."] * 14)
    return {**common, "story_id": "S-2026-10-20-01", "image_lines": ["A synthetic learning moment"],
            "captions": [{"platform": p, "text": body} for p in ["Facebook", "Instagram", "LinkedIn"]],
            "photo_asset_id": "", "facts_used": ["Synthetic fixture, not a real personal story"]}
