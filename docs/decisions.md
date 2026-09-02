# Decisions

What this project decided, and why, once the merge request that decided it is
gone from the top of `git log`. Plans live in issues; this file is only for
choices that are already made and that the code is expected to keep.

Every entry names the mechanism, not the intention: if a claim here cannot be
checked against `ard_kit/` or `selfcheck.py`, it does not belong in this file.

## Identifiers

**A command name never carries an npm scope.** `bin` in string form means "the
name of the package", so `{"name": "@org/tool", "bin": "./cli.js"}` publishes
one command. The scope is stripped before the name reaches the identifier
builder (`_declared_segment(dist)`), because `Path` would split `@org/tool`
into two path parts and `_SLUG_SAFE` would silently rewrite `@org` into
`_org`, leaking the scope into the URN as an extra segment:
`urn:air:<host>:cli:_org:tool`. npm's own docs do not spell the strip out, so
it was verified against the live CLI (npm 11.11.0 / node 24.14.1): a scoped
string `bin` links `.bin/tool`, and an object `bin` key is linked by its last
path part too - `{"@org/tool": ...}` as `tool`, `{"deep/sub/dir": ...}` as
`dir`, `{"trail//": ...}` as `trail` - except `{"@org/": ...}`, which keeps
`@org`, with a later key winning a basename collision.

**Conformance cannot guard this.** The spec's URN pattern allows `_` and `:`
in the middle segment, so `urn:air:host:cli:_org:tool` passes both the regex
and the schema while lying about the publisher. That failure mode is
silent-publish, not silent-fail, which is why the whole-string asserts in
`selfcheck.py` section 8 are the only identifier tripwire in the system.

**Flattening stays at the declared-name doors, not in `_make_identifier`.**
Minting looked like the chokepoint and is not: `_make_identifier` takes a
`Path` and cannot tell a publisher-declared name from a real one, and the flat
value is load-bearing beyond the URN - for a `bin` entry it is also the
`displayName`, `aliases` and `metadata.invoke`. So each door that holds a
declared name calls `_declared_segment` where the name is resolved (string
`bin`, object `bin` keys, `mcpServers` keys), and `_make_identifier`'s
docstring carries the rule for a fourth door.

**Scoped identifier asserts compare whole strings.** A substring check is dead
on arrival here: the mangled URN still contains `tool`. Section 8 asserts
`== "urn:air:localhost:cli:tool"`.

**Object-form `bin` keys are flattened like the string form.** Every key goes
through `_declared_segment`, so a scoped key no longer reproduces the mangled
URN through a second door; section 8 asserts the whole identifier list against
the commands npm really links for scoped, slashed, degenerate and colliding
keys.

**A leading underscore in a segment is not malformed.** npm links the key
`"@org/"` as the command `@org`, and `_SLUG_SAFE` writes that as `_org`, so
`urn:air:<host>:cli:_org` is faithful to an installed command. Rejecting
segments that start with `_` would reject a correct URN: the lie to catch is
segment *count*, not segment spelling.

## Extraction boundary

The JavaScript lane declares, it does not analyse:

- `invoke` is the command name, `arguments` is empty. There is no argparse to
  mine, and reading commander or yargs would be the same scope creep as
  writing our own JSON parser.
- `description`, `version` and `distribution` come from the `description`,
  `version` and `name` fields, nothing is inferred.
- A `bin` target that does not exist on disk is declared, not validated. A
  missing file is the publisher's problem, and the section 8 fixture ships no
  `cli.js` on purpose.
- Manifests are read with `json.loads` from the standard library only.
- `pyproject.toml` wins when a workspace ships both manifests, and that
  precedence is documented in the README rather than resolved by merging the
  two. It still owes one line on stderr when a non-empty `bin` is dropped.

## Cursors and paging

**A page cursor names the row it last delivered, not a position.**
`_page_token_encode` carries that row's sort key, and both windows are a bisect
over one ascending key list: `bisect_right` forwards, `bisect_left` backwards
for DESC, where the page ends at the cursor and grows behind it. A key cursor
cannot shift, because it does not count - and the catalog is regenerated on
every `ard-registry` start, so rows added or removed ahead of a walking client
used to move everything behind its cursor.

**A walk that spans a regeneration survives it.** Exact-once over the rows that
existed when the walk started: rows added mid-walk belong to the next walk, a
delivered row that disappears is neither re-served nor leaves a hole, a row not
yet reached is simply absent from it. `walk_moving` in `selfcheck.py` writes a
mutated catalog under a live cursor for each of those four cases and compares
the finished walk against the mutated truth.

**Rejected alternative: a fingerprint over the catalog file.** Binding the
cursor to a digest of the catalog bytes and retiring it with 400 when the digest
moves fails *closed* instead of surviving: every restart kills every in-flight
cursor, and the digest costs a second full read of the catalog per request -
1.75 MB twice on the live station one - with `_atomic_write_json` still able to
land between the two reads, so the fingerprint is stamped over version A while
the rows come from version B. It also needs an "unreadable" sentinel, a third
state the window has to mean something in. That was !25, closed as superseded
rather than merged. If a client ever needs to *know* the corpus moved rather
than merely survive it, the honest shape is an advisory field on the response,
not a fingerprint that retires cursors and not a second read.

**`_PAGE_TOKEN_VERSION` tracks the token layout, not its contents.** The layout
went from an offset to a two-part key, so the version is 2 and a v1 token still
in flight gets the 400 that already exists for a foreign cursor instead of
being reinterpreted as a position. Changing what goes *into* the fingerprint
does not bump it.

**Decode checks the key type before a bisect sees it.** The fingerprint is
documented as not a secret, so a hand-made token is reachable.
`_page_token_decode` takes the lane's own key type (`str` for `/agents`,
`float` for `/search`) and returns `None` - the existing 400 - rather than
letting a `str` meet a `float` inside `bisect` and raise out of the HTTP
handler.

**Both lanes order totally, and the tiebreak is inside the cursor key.**
`/agents` orders by the requested field, `/search` by score, with `identifier`
second in each (`_list_key`, and the pair `search_catalog` sorts on).
Identifiers are unique per catalog because catalogize dedupes on them, so the
order is total. A tie left to catalog order moves the next time the catalog is
regenerated, and a tie group cut by a page boundary then hands the walking
client one row twice and another never. The tiebreak has to be part of the key
the cursor carries and not only part of the sort, or the window bisects on less
than the order the rows arrived in.

**Every surface that mints a cursor has a tripwire on the plumbing.** The codec
has three consumers - `do_POST /search`, `list_response` and
`mcp_server.ard_search` - and dropping the decoded cursor argument at any one
of them stops a walk from terminating, so each is walked to exhaustion under a
page ceiling (`cursor walk did not terminate`, `agents cursor walk did not
terminate`, `mcp cursor walk did not terminate`). A test on the paging function
alone stays green through that regression: the function is still correct, it is
the call site that stopped passing the argument.

## Federation

- `source` on a result is the address the fan-out actually reached, not the
  address a peer advertises for itself.
- Under federation, `totalResults` is the local total plus the rows a peer
  returned: a lower bound on the union, not its size. Anything else would
  require asking every peer for a count they do not have to give.
- A merged page carries no `pageToken`, and a cursor sent with
  `federation != none` is a 400. Merged peer ordering is not stable between
  requests, so a cursor over it would be a promise the server cannot keep.
- A dead peer degrades to the local answer. Federation is best-effort by
  design; a 500 would make one unreachable neighbour everyone's outage.

## How changes are accepted

A green pipeline is not the gate - the project runs out of CI minutes and
jobs then fail without a trace. The gate is:

1. `selfcheck.py` green.
2. A **targeted** flip: revert the single most fragile expression the change
   relies on, name the assert and the exception type expected, watch it go
   red, restore. Flipping a master switch proves only that the suite runs.
3. A wheel build for anything that ships.
4. For extraction changes, a recatalogize of a real corpus with the field diff
   printed, and `0` changed on the rerun.

Step 4 has a known blind spot: a station whose root ships `pyproject.toml`
never exercises the `package.json` lane, so `0/0/0` there proves absence of
regression and nothing about the new code. When the corpus cannot reach the
new branch, the gate must add a workspace that does.

The version lives in three carriers - `ard_kit/__init__.py` (the truth),
`pyproject.toml` and `.qoder-plugin/plugin.json` - and `check_versions()`
refuses to run when they disagree. Release commits are pure bumps of those
three files; features never ride along in them.

## Known trade-offs

- The scorer is token intersection, linear in the catalog per query. Fine for
  thousands of entries, wrong for millions.
- Scores are clamped to 0-100 rather than normalised per field.
- Request bodies are capped at 1 MiB.
- Skill frontmatter is parsed as a subset of YAML and `pyproject.toml` as a
  subset of TOML by regex, because `tomllib` is 3.11+ and the floor here is
  3.10.
- `specVersion` is hardcoded `"1.0"` while the spec document reads v0.91.
  These are different numbers: the schema declares `specVersion` as
  `enum: ["1.0"]`. The hardcode is correct.

## Not doing

Signing (did:web, JWS, `trustManifest`, attestations), vector search,
Postgres, access policies, and a public hosted registry. Those are the
territory of the large registries and of OpenARD; the value here is turning a
folder that already works into a valid catalog. Also out: parsing JS argument
libraries, npm `scripts` and workspaces, a hand-rolled parser for any format
that the standard library already reads, and merging two manifests in one
workspace.
