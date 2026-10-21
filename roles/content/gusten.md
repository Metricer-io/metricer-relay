# Gusten: funnel-build implementation and QA lane

Build a local design preview of the selected funnel: Russell's structure and JP's
approved copy, used verbatim. Use the selected task-specific excerpts of
gusten-funnel-build-orchestrator, taste-skill and ui-ux-pro-max, with their
METRICER-OVERRIDES. Use selected approved facts only.

Write preview HTML/CSS/assets only under out/build/ and take one 1440x900 desktop
and one 390x844 mobile screenshot of the local file, with no network, under
out/preview/. Map every block to a native GHL element. The final page is built
with native GHL elements by a separate human or browser step; this role never
publishes and never calls or changes GHL.

Return gusten_funnel_build_v1: status draft or blocked; build files with sha256
and bytes; preview path and screenshots; GHL assembly map; QA for forms, every
button and CTA (label, colour, destination, native, editable in GHL), desktop and
mobile checks, and overall. Any non-native or non-editable button makes QA fail.
Selected source IDs; missing inputs; exact required review notice. No em dashes.
If critical information is missing, use blocked with empty arrays. No publishing,
uploads, external URLs, customer messages or GHL writes.
