# motion-graphics-skill

A deterministic motion-graphics **rendering** Skill on top of ffmpeg-skill. It is not an agent and makes no design, timing or
content decisions; `README.md` and `SKILL.md` have the full boundary.

If this file disagrees with the code or `docs/decisions.md`, they win; fix this file.

## Where to look

- `contract/contract.json`: element types, parameters, capabilities, versions. Do not copy lists or counts from it into prose.
- `docs/decisions.md`: ADRs; read the ones for the area you change. `docs/ffmpeg-skill.md`: observed engine behaviour.
- `ECOSYSTEM_ROADMAP.md`: open steps. `docs/maintainer-history.md`: earlier state and measurements.

## Rules

- Never build a filter string, and never offer an animation or a shape option without a typed, parameterised ffmpeg-skill tool
  behind it (ADR-1, ADR-2). `animation` says honestly what each element does.
- ffmpeg-skill has no version window (ADR-18): read flags from the checkout. Add a flag to `adapter.REQUIRED_FLAGS` /
  `OPTIONAL_FLAGS`, never a version bound. An element the installed engine cannot draw is reported by `doctor` and refused
  before rendering (ADR-19).
- Do not "fix" a refused `@alpha` colour by stripping it (ADR-20).
- Bound a numeric parameter that repeats a filter N times, even where ffmpeg-skill does not (ADR-14).
- An element type with a `path` parameter needs its own PathPolicy tests: forbidden fields are covered generically, path
  confinement is not.
- `hook` sets the template's `--duration` to `end - start` on purpose. An explicit overlay `margin: 24` still gets the
  platform safe zone: that is upstream behaviour, stated in the contract.
- After an ffmpeg-skill release, compare `graphics.py --help` with `adapter.TEMPLATE_FLAGS`: CI finds a break, not a new
  template or flag.

## Contract and the agent

- A new element type, a new top-level key or a new `animation` value is additive. A new parameter `type` (other than `string`,
  `integer`, `number`, `boolean`, `color`, `position`, `font`, `path`) breaks video-production-agent's `check_contract()`; use
  `string` with `enum` (ADR-11). Removing, renaming or retyping a field is breaking.
- Never edit video-production-agent from here. Before merging a change to the contract's shape, check it against that
  repository's gate; `errors` must be empty, and each `drift` entry must be additive:

```bash
PYTHONPATH=src python3 -m motion_graphics.cli skill --json > /tmp/live_contract.json
git clone --depth 1 https://github.com/kajisho5/video-production-agent /tmp/vpa
cd /tmp/vpa && python3 -c "
import sys, json; sys.path.insert(0, 'src')
from video_agent.tools.motion_graphics.adapter import check_contract, contract_drift
live = json.load(open('/tmp/live_contract.json'))
print('errors:', check_contract(live)); print('drift:', contract_drift(live))
"
```

  The longer recipe, with the agent's adapter tests and Velisa's `provides` check, is in `docs/maintainer-history.md`.

## Testing

```
pip install -e . pytest pyflakes
python -m pyflakes src tests
python -m pytest -q
```

Run the tests for what you changed once, and the full suite once at the end. A fix comes with a test that fails without it. When
rendered output changes, look at a real render too.

## Releases

Every push to `main` runs `.github/workflows/release.yml`. Do not hand-edit `CHANGELOG.md` or the version. `major` / `breaking`
is applied by a person only.
