# Procedural Metricer header layout

Header slides (`p3-header`, including legacy briefs without a layout field) now use
code-drawn abstract lavender ribbons. They no longer generate background scenery.
An existing source image argument is ignored for this layout; it remains used by
the labelled-step layout, whose provider behavior is unchanged.

The approved direction uses original registered Sinar Bold up to 134 px for the
heading, Sinar Regular 52 px for descriptions, and Bold 40 px for CTAs. The text
column starts at x60 and is 960 px wide. Heading fit can reduce the size to 84 px,
with at most three lines. Descriptions have at most three readable lines and
preserve explicit rows, prefer sentence boundaries, and avoid isolated last words.
Content that cannot fit is refused, never dropped or rewritten. These are template
defaults, not claims about the exact font sizes in flattened reference images.

Met is the hash-verified original, scaled without cropping, recolouring or changing
its aspect ratio. Its transparent padding is accounted for when placing the visible
right edge at x1024 and top at y48. Its alpha status is recorded; opaque originals
still produce a review warning. The palette is #FDFDFE, #F3F1FE, #EDEBFD, #E0DBFD,
and #FEFEFE. No generated objects, text, noise, icons, cards or page numbers appear
in this header background. Free-text design notes do not add graphic elements.

## Existing Relay interface

Use the same submit/start/get-image-result flow and owner-scoped file retrieval.
No new tools, parameters or output-contract fields are needed. Header requests
still validate policy/manifest/caller/asset hashes, preflight text, consume their
one-shot job marker and obey any configured Relay run cap. They launch no provider
or worker container and report zero model tokens with `model: null`.

The render report records `execution.mode: local-compositor`, `model_invoked: false`,
no supplied style references, and no generated background. Composition records the
procedural generator/version, actual background PNG hash, pinned renderer hash,
font runs, assets used, geometry, Met alpha status and final-pixel palette checks.
The download format and ownership checks are unchanged.

The header layout is text plus ribbons, not an arbitrary carousel-layout engine.
It does not implement illustration or long checklist directions from free text.
In particular, a four-row checklist plus supporting text can exceed its three-line
description bound; inspect fit rather than promising support for that structure.

## Deployment boundary

This change is not a deployment. A reviewed release must update only the image
policy renderer_sha256 and release_id to the merged release, then restart the
public and private services because both import the renderer. The provider hash,
asset registry, OAuth identity, content policy, run limits and existing job records
do not need changes. Prepare a fresh request after deployment; never modify an
old frozen request or convert a failed job into success.

Validation uses focused header/dispatcher checks with synthetic copy and private
registered assets. Original font/image binaries, private task IDs and campaign
renders are excluded from this repository. No generation is needed for these tests.
