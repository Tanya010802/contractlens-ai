# ContractLens AI

**Find API changes that could break existing clients, before you release them.**

ContractLens compares an old and a new OpenAPI file, lists the changes that may break apps already using the API, and shows exactly where each one is in both files.

![Comparison report showing a new required field, with evidence from both files](docs/report.png)

## What it catches

ContractLens has 16 rules. **High** changes can make existing calls fail. **Medium** ones depend on how a client uses the value.

| Area | What it reports |
|---|---|
| Endpoints | Removed operations, removed success codes, removed content types |
| Login | New or stricter login requirements, such as an extra OAuth scope |
| Parameters | Query, path, header and cookie parameters that become required or change type |
| Request body | A body or field that becomes required, fewer allowed values, tighter limits, changed patterns, incompatible types |
| Responses | Removed fields, fields that may now be missing or null, incompatible types, new values |

Direction matters. Allowing `number` where a request took `integer` is safe, but returning `number` where clients expect `integer` isn't.

It follows nested objects, arrays and `$ref` links inside the same file. Safe changes, such as a new optional field or a renamed path placeholder, aren't reported.

See a [sample report with 10 findings](docs/sample-report.md).

## Where AI is used

Fixed rules in Python find every change, so the same two files always give the same report. AI is optional. It only suggests test ideas for a change the rules have already found, and it receives only that finding, not the full API files. Its reply is checked against a fixed structure before it's shown.

## Run it

You need Python 3.12+ and Node.js 22+.

```sh
git clone https://github.com/Tanya010802/contractlens-ai.git
cd contractlens-ai
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
python -m pip install -r requirements-dev.txt
npm --prefix frontend ci
npm --prefix frontend run build
python -m uvicorn contractlens.api:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000>, click **Load sample**, then **Compare specifications**. The API docs are at <http://127.0.0.1:8000/docs>.

### From the command line

This needs only Python:

```sh
python -m contractlens examples/orders-before.json examples/orders-after.json --fail-on-high
```

| Exit code | Meaning |
|---|---|
| 0 | Report created |
| 1 | `--fail-on-high` was used and a high-priority finding was reported |
| 2 | Invalid input |

Exit code 1 lets a CI pipeline stop a release.

### With Docker

```sh
docker build -t contractlens-ai .
docker run --rm -p 127.0.0.1:8000:8000 contractlens-ai
```

### Turn on AI test ideas (optional)

Set `OPENAI_API_KEY` and `OPENAI_MODEL` before starting the server, using a model that supports Structured Outputs. Suggested tests are not run. Don't make this endpoint public without a login and rate limits.

## Tests

```sh
python -m pytest --cov=contractlens
```

62 tests check that each breaking change is reported and that safe changes stay quiet. They also cover nested and circular references, invalid input, the API, the command line and the AI response checks. GitHub Actions runs them on every push and pull request.

### Tried on a real API

Comparing GitHub's public API descriptions for Enterprise Server 3.16 and 3.17 gave 95 findings, including all 33 operations missing from the newer file.

## Built with

Python, FastAPI, React, Vite, pytest, Docker and GitHub Actions

## Known limits

A report with no findings doesn't prove that a release is safe. ContractLens reads OpenAPI 3.0 and 3.1 files in JSON only, and doesn't call a running API.

It doesn't yet check:

- removed parameters, response headers, callbacks or webhooks
- `additionalProperties`, `uniqueItems`, `const` or exclusive limits
- a type added to a field that had none
- login methods that keep their name but work differently

Schemas that use `allOf`, `anyOf`, `oneOf` or links to other files are skipped, and the report shows a warning.
