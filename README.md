# Trading Skills Suite

Monorepo for OpenClaw/ClawHub trading skills: Binance, Hyperliquid, Bybit, OKX. Read-only skills first; anything that holds keys ships only after the risk rails exist. Companion to the already-published [binance-signal-engine](https://clawhub.ai/eplt/skills/binance-signal-engine), which can be folded in later without changing its ClawHub slug.

## Layout

```
skills/
  market-data-unified/     # 📡 cross-exchange public data (no keys)       — v0.1.0
  binance-signal-engine/   # 📊 multi-timeframe TA signals (no keys)      — v1.0.5 (ported)
  multi-exchange-portfolio/ # 💼 read-only balances/positions/USD totals  — v1.0.0
  trading-risk-rails/      # 🛑 pre-trade risk validation + daily ledger — v1.0.0
  hyperliquid-vault-scout/ # 🔭 HL wallet/vault due diligence + HIP-3 dex map — v1.0.0
  <next-skill>/            # each folder = one self-contained ClawHub bundle
tests/
  conftest.py              # fake exchanges + shared fixtures (no network)
  test_<skill>*.py
tools/
  check_bundle.py          # publication gate: bytecode/junk/size/SKILL.md shape
.github/workflows/ci.yml   # lint + format + tests + coverage + bundle gate
```

### Repo rules (why this repo is shaped this way)

1. **One repo, many skills.** ClawHub publishes *folders*, not repos — `clawhub skill publish <path>`. Slugs are registry-side, so repo layout never breaks installs.
2. **Bundles are self-contained.** A skill folder ships exactly what is inside it. No shared Python package across skills; if two skills need the same helper, duplicate it or vendor it at publish time. Tests compensate via fakes instead of shared runtime code.
3. **Each skill folder gets its own `.clawhubignore`.** The CLI reads ignore files *at the publish root*, so a root-level file does not protect subfolders.
4. **Publication gates are CI, not memory.** The v1.0.3 incident: one `__pycache__/*.pyc` in the upload makes ClawHub's scanner hard-fail ("could not complete"), the version is never retried, and you lose a release slot. `tools/check_bundle.py` fails the build before that can happen.

## Development

```bash
uv sync                      # python 3.13 pinned via .python-version
uv run pytest                # unit tests (hermetic, mocked venues, cov gate 70%)
uv run ruff check .          # lint
uv run ruff format .         # format
uv run python tools/check_bundle.py
```

Long version of CI in one line:

```bash
uv run ruff check . && uv run ruff format --check . && uv run pytest && uv run python tools/check_bundle.py
```

### Testing philosophy

- **Unit (default, hermetic):** every skill is structured so its engine class takes injected exchange objects; `tests/conftest.py` ships a `FakeExchange` (duck-typed, supports canned payloads and raised ccxt/standard errors). No network, deterministic, fast.
- **Error isolation is a tested behavior:** one dead venue must yield an error row, never an aborted run.
- **Integration (`-m integration`, opt-in):** testnet-only credentials via CI secrets (`workflow_dispatch`); never mainnet keys, never in default runs. Binance spot testnet: `testnet.binance.vision`; Hyperliquid: `api.hyperliquid-testnet.xyz`.
- **Coverage floor** enforced in `addopts` (`--cov-fail-under=70`).

## Publishing

From the skill folder (CLI honors `.gitignore` + `.clawhubignore` and skips dotfiles — never zip via Finder):

```bash
cd skills/market-data-unified
npx clawhub@latest skill publish . --slug market-data-unified --version X.Y.Z
```

If a publication check reports *"could not complete"* with a clean bundle, that is platform-side: request a retry at the [clawhub repo issues](https://github.com/openclaw/clawhub/issues) or `POST /api/v1/skills/<slug>/rescan`.

## Roadmap (per suite strategy doc, key-holding skills deferred)

| Order | Skill | Keys? | Status |
|-------|-------|-------|--------|
| 1 | `market-data-unified` | none | ✅ v0.1.0, tested |
| 1b | `binance-signal-engine` | none | ✅ v1.0.5 ported: ccxt.exchanges guard + 32 new tests, published at [clawhub.ai/eplt/binance-signal-engine](https://clawhub.ai/eplt/skills/binance-signal-engine) |
| 2 | `hyperliquid-market-intel` | none | ✅ v1.0.0 — funding/OI/movers across the full HL perp universe, zero third-party deps |
| 2b | `trading-risk-rails` | none | ✅ v1.0.0 — pre-trade ALLOW/DENY verdicts, daily ledger, circuit breaker; zero network I/O |
| 3 | `multi-exchange-portfolio` | read-only keys | ✅ v1.0.0, tested — balances/positions/USD totals, agent-wallet guidance for Hyperliquid |
| 4+ | execution skills (binance / hyperliquid / …) | trade keys / agent wallets | blocked on design decisions |

Security posture for key-holding skills (non-negotiable before shipping them): agent-wallet/API keys that cannot withdraw, `requires.env` + `primaryEnv` declared accurately, dry-run as the default mode, and explicit external-endpoint tables in every SKILL.md.
