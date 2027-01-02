# Scoped repair preview

Construct `gitpilot.repair.scoped.scoped_app(ledger, ports)` only in an isolated
review process. The default application and its clients keep their existing routes.
This profile accepts a single existing, non-executable Python source file and a
content-only diff for the SelfRepair greeting case. It never executes that source.

The operator authenticates the caller and stores the reviewed request digest,
case revision, trusted offline mirror, exact full commit, resolved model, one
attempt and required test identifier. A change to the request, including the
deny list or issue text, invalidates the digest. Supply a separate validator
that binds the executed tests to the permit and patch. The coder must report
its resolved identity, demo flag and fallback state. No provider is wired by
default. These adapter claims require a trusted host. Do not mount publicly.

The local SQLite file is private per operator. Preserve it across restarts.
An incomplete attempt consumes the reservation. Stop serving the adapter to
roll back and reconcile incomplete rows manually before discarding the mirror.
SelfRepair alone decides whether independent application and replay pass.
No adapter here is authorized to publish, push, create a PR or approve a release.

## Reproduce

Use the exact sibling checkouts in `.github/workflows/scoped-repair.yml` at
`.fixture/selfrepair` and `.fixture/replay` in a disposable Python 3.11 environment.

```sh
python -m pip install -e ".fixture/selfrepair[dev,server]" python-dotenv
export SELFREPAIR_ENV=test LM_SELFREPAIR="$PWD/.fixture/selfrepair" PYTHONPATH="$PWD/.fixture/replay/src"
python -c 'import langreplay.lm_replay'
python -m pytest -v tests/test_repair_pinned_commit.py tests/test_repair_model_context.py tests/test_lm_repair_scope.py tests/test_lm_selfrepair.py
```

The paired case replaces only the preview port of the pinned maintenance test.
Its deterministic coder, grant and isolated environment reports are fixtures.
The branch moves, the approved Git object stays fixed, and two disposable
copies receive independent checks. The original source and guard are compared
by LangReplay. The test makes no live model call and supplies no deployment evidence.
