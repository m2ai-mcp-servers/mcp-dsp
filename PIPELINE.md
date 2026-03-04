# MCP-DSP-GAME: Pipeline to Demo-Ready

**Last Updated**: 2026-02-27
**Status**: Code Complete (Phases 0-3), NOT Demo-Ready
**Tests**: 101 passing (67 original + 34 integration harness)
**Dependencies**: Updated Feb 2026, all compatible

---

## Gap Analysis: Code Complete vs Actually Works

### What Works Today (Validated Feb 2026)

| Component | Status | Evidence |
|-----------|--------|----------|
| Python MCP server imports | WORKS | `FastMCP` 3.0.2 backward-compatible, all 8 tools register |
| Data models (FactoryState, etc.) | WORKS | 16 unit tests + 9 schema compat tests |
| Recipe database (53 recipes) | WORKS | 22 unit tests, dependency graph traversal verified |
| Bottleneck analyzer | WORKS | Detects starvation/blocked/low-efficiency from mock data |
| Power analyzer | WORKS | Deficit detection, accumulator tracking, consumer breakdown |
| Logistics analyzer | WORKS | Belt saturation, throughput requirements, upgrade recs |
| WebSocket client (RealTimeStream) | WORKS | Connects to mock server, parses JSON, tracks latency |
| Data source router | WORKS | Real-time preference, fallback to save file, status reporting |
| Mock WebSocket integration | WORKS | Full pipeline: mock game -> WebSocket -> analyzers |
| Save file data path (power only) | WORKS | Power metrics extracted correctly from mock GameSave |
| Dependencies (Feb 2026) | WORKS | fastmcp 3.0.2, websockets 16.0, pydantic 2.12 -- no breaking changes |

### What Does NOT Work (Critical Gaps)

#### Gap 1: No consumptionRate in Real-Time Data [HIGH]
**Impact**: Bottleneck analysis from real-time data cannot track consumption.

The C# `ProductionMetric` class has NO `consumptionRate` field. The Python parser defaults to 0.0. This means:
- `ItemMetrics.net_rate` is always equal to `production_rate` (consumption = 0)
- Bottleneck detection relies on `input_starved` / `output_blocked` flags instead
- This works for binary detection but cannot quantify how much consumption is happening

**Fix**: Either add `consumptionRate` to the C# plugin, or derive it from recipe inputs and assembler production rates on the Python side.

#### Gap 2: Save File Production Rates are Zero [HIGH]
**Impact**: Save file analysis produces zero production/efficiency data.

`FactoryState.from_save_data()` hardcodes:
- `production_rate = 0.0` for all assemblers
- `theoretical_max = 0.0` for all assemblers
- `input_starved = False` always
- `output_blocked = False` always

This means save file analysis only provides:
- Power metrics (generation, consumption, accumulators) -- these work
- Assembler counts and recipe IDs -- metadata only, no rates

**Fix**: Calculate production rates from recipe database using `assembler.speed` and recipe time. Detect starvation from input/output buffer states in the save data.

#### Gap 3: _merge_production_stats is a No-Op [MEDIUM]
**Impact**: Historical production statistics from save files are not extracted.

The `statistics` field in GameSave contains `FactoryProductionStat` per factory with historical production/consumption data. This is never parsed -- the function body is `pass`.

**Fix**: Implement statistics parsing to populate `planet.production` dict with item-level rates.

#### Gap 4: C# Plugin Never Tested In-Game [CRITICAL]
**Impact**: The entire real-time data path is unvalidated against actual DSP.

The BepInEx plugin (`src/bepinex_plugin/`) has:
- Harmony patches for AssemblerComponent, PowerSystem, CargoPath
- WebSocket server on port 8470
- MetricsCollector accumulator

None of this has been tested with a running DSP instance. Potential issues:
- DSP version compatibility (0.10.33 was targeted, current may differ)
- Harmony patch signatures may have changed
- Thread safety under real game load
- Memory/FPS impact unknown
- WebSocket server binds to `IPAddress.Any` (not just localhost as documented)

**Fix**: Requires Windows machine with DSP installed. No workaround.

#### Gap 5: No Real Save File Tested [MEDIUM]
**Impact**: Vendored qhgz2013 parser never validated against actual .dsv files.

The parser is structurally correct (imports work, mock objects parse) but has never processed a real save file. Potential issues:
- Binary format version compatibility
- Large save file memory usage
- Missing attributes in newer game versions

**Fix**: Obtain a real .dsv save file. Can be done without running the game (save files are in `Documents/Dyson Sphere Program/Save/`).

#### Gap 6: WebSocket Server Security [LOW]
**Impact**: C# WebSocket server binds to `IPAddress.Any` instead of `IPAddress.Loopback`.

Line in `WebSocketServer.cs`:
```csharp
_listener = new TcpListener(IPAddress.Any, _port);
```

Should be:
```csharp
_listener = new TcpListener(IPAddress.Loopback, _port);
```

**Fix**: One-line change. Low risk but should be fixed before any distribution.

---

## Minimum Viable In-Game Test

The simplest thing to validate with a running DSP instance:

1. **Install BepInEx** (5.x) into DSP game directory
2. **Build and deploy** the C# plugin DLL
3. **Launch DSP**, load any save
4. **Verify plugin loads**: Check BepInEx log for "DysonMCP initialized"
5. **Test WebSocket**: `wscat -c ws://localhost:8470` -- should receive JSON
6. **Validate JSON schema**: Compare actual output to `MetricsSnapshot` C# model
7. **Connect MCP server**: Run `dyson-mcp` and call `connect_to_game`
8. **Run analysis**: Call `analyze_production_bottlenecks` with live data

**Minimum required**: Steps 1-6 validate the plugin works. Steps 7-8 validate end-to-end.

---

## Demo Readiness Checklist

### Phase A: Can Ship Without Game (Done)
- [x] MCP server starts and registers all 8 tools
- [x] Mock WebSocket proves full pipeline works
- [x] Analyzers produce correct results from synthetic data
- [x] Router fallback logic works
- [x] 101 tests pass
- [x] Dependencies updated and compatible (Feb 2026)

### Phase B: Requires Real Save File (Easy)
- [ ] Obtain actual DSP .dsv save file
- [ ] Test vendored parser against real save
- [ ] Verify power extraction accuracy
- [ ] Fix `from_save_data()` production rate calculation
- [ ] Implement `_merge_production_stats()`

### Phase C: Requires DSP Running on Windows (Hard)
- [ ] Build C# plugin for current DSP version
- [ ] Deploy to BepInEx and verify load
- [ ] Validate WebSocket JSON output matches schema
- [ ] Measure FPS impact
- [ ] Fix `IPAddress.Any` -> `IPAddress.Loopback`
- [ ] End-to-end: game -> plugin -> WebSocket -> MCP server -> Claude

### Phase D: Demo Polish
- [ ] Add `consumptionRate` to C# plugin OR calculate from recipe DB
- [ ] Record demo video: bottleneck detection
- [ ] Record demo video: power analysis
- [ ] Write Claude Desktop MCP config example
- [ ] Portfolio page integration

---

## Concrete Next Steps (Priority Order)

### 1. Fix Save File Production Rates [2-4 hours]
No game required. Use recipe database to calculate rates:
```python
# In from_save_data(), replace hardcoded zeros:
recipe = recipe_db.get_recipe(assembler.recipeId)
if recipe:
    theoretical_max = recipe.items_per_minute
    # Use speed multiplier from assembler if available
    production_rate = theoretical_max * (assembler.speed / 10000)
```

### 2. Implement _merge_production_stats [2-3 hours]
No game required. Parse `statistics.factoryProductionStat` to get per-item historical rates.

### 3. Add Consumption Rate Derivation [1-2 hours]
No game required. For real-time data, calculate consumption from recipe inputs:
```python
# For each assembler producing at rate R with recipe requiring inputs:
for inp in recipe.inputs:
    consumption = (R / recipe.output_count) * inp.count
```

### 4. Obtain Real Save File [30 min]
Need access to any machine with DSP installed. Copy a .dsv file from the save directory.

### 5. Build and Test C# Plugin [4-8 hours]
Requires Windows + DSP + Visual Studio / dotnet CLI + BepInEx 5.x.
This is the critical path item that cannot be parallelized.

### 6. Demo Video [2-3 hours]
After plugin is validated, record:
- Claude Desktop asking "What are my factory bottlenecks?"
- MCP server connecting to live game
- Real-time analysis results

---

## Architecture Notes

### Data Flow (Current)
```
Mock WebSocket ----ws://---> RealTimeStream ---> DataSourceRouter -+-> Analyzers -> MCP Tools
                                                                   |
Mock GameSave --parse()----> SaveFileParser  ---> DataSourceRouter -+
```

### Data Flow (Target)
```
DSP Game + BepInEx Plugin --ws://8470--> RealTimeStream ---> Router -+-> Analyzers -> MCP Tools -> Claude
                                                                     |
.dsv Save File --parse()-----------> SaveFileParser ---> Router -----+
```

### Dependency Versions (Feb 2026)
| Package | Installed | Required | Notes |
|---------|-----------|----------|-------|
| fastmcp | 3.0.2 | >=0.2.0 | Major version bump, API backward-compatible |
| websockets | 16.0 | >=12.0 | `websockets.server.serve` deprecated, use `websockets.serve` |
| pydantic | 2.12.5 | >=2.0 | No issues |
| aiofiles | 25.1.0 | >=23.0 | No issues |
| pytest | 9.0.2 | >=7.4 | No issues |
| pytest-asyncio | 1.3.0 | >=0.21 | No issues |

### Test Coverage Summary
| File | Tests | Type |
|------|-------|------|
| test_analyzers.py | 17 | Unit (analyzers) |
| test_recipe_database.py | 22 | Unit (recipe DB) |
| test_factory_state.py | 16 | Unit (data models) |
| test_save_parser.py | 12 | Unit (file parsing) |
| test_integration_harness.py | 34 | Integration (WebSocket, router, pipeline) |
| **Total** | **101** | |
