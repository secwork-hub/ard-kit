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

**The sidecar and the catalog agree on every identifier, checked once over the
whole output.** `main()` writes the catalog from `deduped` (first-wins) but the
`.inspect.json` sidecar from `all_schemas`, so a twice-minted URN - "my tool.py"
and "my_tool.py" both slug to `scripts:my_tool` - used to pair the winner's entry
with the loser's schema and ship two different `invoke` strings for one id. Every
schema write site is now `setdefault` and both cross-lane merges are first-wins,
so the same winner survives on both sides. The acceptance is one assert over the
whole output, not a per-lane convention: after the dedupe and before either file
is written, every catalog id must have a sidecar schema whose `invoke` equals the
entry's `metadata.invoke`, and no id may carry a bare `""`/`.`/`..` `:`-section.
It fails closed - a divergence publishes neither file - and it covers lanes that
do not exist yet: a new lane that mints a taken URN with a different invoke
reddens the assert without anyone remembering the rule.

**A `[project.scripts]` name is not slug-safe on charset alone.** `_TOML_KEY`
admits `.`, so a bare `..` key parsed cleanly and minted `urn:air:<host>:cli:..`
- an Escape claiming a location outside the scan root. The pyproject door now
runs `_declared_segment(command)` and skips the entry when it flattens to
empty/`.`/`..`, the guard the `mcpServers` and object-`bin` doors already had;
the bare-section contract in the whole-output assert is its backstop. `_TOML_KEY`
never admits `/`, so for an honest key the flatten is identity and nothing
changes (`hybtool` still mints `cli:hybtool`). A comment that justified the
missing check by claiming `_TOML_KEY` "happens to constrain to exactly the
slug-safe set" was false and is gone in the same change - a wrong comment
defending an absent guard outlives the guard's absence.

**`_declared_segment` splits on `/` only - `[F1] → skipped: platform-conditional,
add when a Windows-separator gate exists`.** On POSIX a backslash in a declared
name is an ordinary character, so `a\b` is one faithful segment minting `cli:a_b`.
Splitting on `\` too - the proposed platform-divergence fix - would mint `cli:b`:
a shorter, wrong tail, one lie traded for another. The divergence is real only
where `Path` treats `\` as a separator (Windows), and this tree runs on POSIX;
the docstring carries the rule so a fourth door or a Windows port re-reads it
instead of "fixing" the split. Revisit only beside a real Windows-separator gate,
never as a standalone edit to the split.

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

The MCP client-config lane also declares rather than analyses, and one of the
things it declares reads as a lie if it is dropped:

**A root `.mcp.json` is read by `main()`, because `catalog_directory` cannot
reach it.** The rglob door walks under a `--dir`, and a client config sits
above every scan dir by definition, so the servers a workspace declared stayed
invisible to the catalog an agent asks "which of these can do X". `main()`
reads it before the "no scan directories found" check and appends its entries
to the tail, which is what keeps re-catalogizing an existing catalog a pure
append: the station one went 1438 -> 1457 with the prefix identical, nothing
removed, nothing pre-existing changed, and the `.inspect.json` sidecar
unchanged. A workspace holding nothing but a client config is catalogable on
its own (`mcponly`, section 2d).

**`env` is never copied.** Client configs keep their secrets there and the
catalog is served over HTTP. Section 2d writes `s3cret-not-cataloged` into a
fixture `env` and asserts it is absent from the whole catalog; the station
audit counted 18 `env` pairs of 8+ characters, and no value and no key name of
them reached the catalog.

**An http-only server's `invoke` is its `url`, not `''`.** `shlex.quote("")` is
the two-character string `"''"`, it survives `.strip()`, and `cmd or server_url`
then prefers the garbage over the url. That shipped in 0.15.9 through both
doors. Fixed once, in the shared `_catalog_mcp_file` - the empty command is
skipped instead of quoted - and asserted from both doors on purpose, 2a at the
rglob one (`mcp:scripts:web-check`) and 2d at the root one (`memory-gw`),
because the fix lives in a helper neither caller owns.

**`disabled` is carried in metadata, not dropped and not written into the
description.** 8 of the station's 19 declared servers are `"disabled": true`,
and the host's live mount set is exactly the 11 that are not. Skipping them was
the rejected alternative: under JIT mounting a server the host has not mounted
is the case discovery exists for. It lands in `metadata.disabled` because
`registry.py` indexes `displayName`, `description`, `aliases`, `tags` and
`representativeQueries` only - metadata is not search text - so the flag rides
the result without letting a capability query be answered by the word
"disabled". Section 2d asserts both values and that absence reads as `False`.

**A client config carries no capability prose, so the description is the fixed
`MCP server <name> (<stdio|http>).`** Honoring a publisher-declared
`description` key was rejected as speculative: the station's per-server keys
are only `args`, `command`, `disabled` and `env`. Measured against the live
station catalog, a name-token query ranks its card first at score 100 while a
capability query does not reach it - "browser automation CDP control" leaves
`cloakbrowser` out of the top 50 - and capability discovery two-hops through
the SKILL.md that documents the server. Writing prose onto the card by hand is
the metadata-file posture this project exists to avoid.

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

**The live cursor binding is the query, not the catalog bytes.** What is
rejected above is a fingerprint over the *catalog file*; the cursor that ships is
bound to the *query* that minted it. `query_fingerprint(text, type_filter)` is a
16-hex sha256 of the query, stamped into the token as `q` (`_page_token_encode`),
and `_page_token_decode` returns `None` - the existing 400 - when a token's `q`
does not match the query it is presented to, because a cursor replayed against a
different text or filter would page through a different result set. That binding
is to the query's identity, so it survives catalog regeneration exactly like the
seek key; it is not a claim that the corpus is unchanged. There is no
`catalog_fingerprint` in the tree - the epitaph is "the catalog-byte binding was
replaced by the seek cursor, and the query binding is live", not "the cursor is
unbound" and not "one fingerprint covers every surface".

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

A green pipeline is not the gate for most work - the pipeline adds exactly one
check the landing environment cannot reproduce, the pinned conformance step;
the rest of it is the local gate run again, and CI has run out of minutes
before, failing jobs without a trace. It is narrowed, not waived: that step
lives inside the single `selfcheck` job, and its network download is forbidden
in the landing environment, so a gate-branch does not run a different job - it
reads the same `selfcheck` result before `main` has moved. Everything else
lands on the local gate below and never waits for CI. The gate is:

1. `selfcheck.py` green.
2. A **targeted** flip: revert the single most fragile expression the change
   relies on, name the assert and the exception type expected, watch it go
   red, restore. Flipping a master switch proves only that the suite runs.
3. A wheel build for anything that ships.
4. For extraction changes, a recatalogize of a real corpus with the field diff
   printed, and `0` changed on the rerun - of the catalog **and** the
   `.inspect.json` sidecar: two files, not one.

Step 4 has a known blind spot: a station whose root ships `pyproject.toml`
never exercises the `package.json` lane, so `0/0/0` there proves absence of
regression and nothing about the new code. When the corpus cannot reach the
new branch, the gate must add a workspace that does.

The version lives in three carriers - `ard_kit/__init__.py` (the truth),
`pyproject.toml` and `.qoder-plugin/plugin.json` - and `check_versions()`
refuses to run when they disagree. Release commits are pure bumps of those
three files; features never ride along in them.

**Changes land fast-forward-only - linear, no merge commit.** Re-established
by the 0.15.7 release, whose bump, docs and fix commits landed with no merge
commit between them, so the rule is asserted here rather than remembered.
Landed by `git merge --ff-only` and a push, never the platform merge button:
`merge_method` is `merge`, so the button would write a two-parent commit; the
rule is a lander convention, not platform-enforced. An MR and its gate-branch
are for changes that must wait on the pinned conformance check - logic and
extraction. A pure bump or a docs-only edit cannot fail it, so it lands by a
direct ff-push to `main` (both remotes, single-parent), the MR trail optional.

**A pure bump does not wait for the pipeline.** It rides no gate-branch: a
logic-free carrier bump cannot fail the pinned conformance step, and the
three-carrier agreement is checked in a versioned place - `check_versions()`
inside `selfcheck.py`, which the `selfcheck` CI job runs on every push
(`.gitlab-ci.yml` has no `rules:`); the pre-push hook is the same check
faster and locally, per-clone and not in the repo. Logic and extraction
changes are the opposite - they ride a gate-branch and wait for conformance.
Not waiting is not skipping: the bump's pipeline still runs, so a red one on
`main` is read at the next landing, not never - the CI file records the
precedent, a relative `catalogize.py` path that died with Errno 2 and was
"masked until now by the missing runner quota". The fate is fixed here on
purpose; letting it drift between "gate-branched" and "does not wait" is
worse than either.

## Release routine

Publishing and its verification are run, not recalled - each step below has
burned a release by being remembered instead of executed.

**Publish explicit filenames; check `dist/` against the two expected names
before `twine`.** Never a `dist/*` glob: `DeleteFile` has reported success on
a stale prior-version sdist+wheel while the files persisted, and a glob would
have shipped them. PyPI is append-only, so a wrong upload is retracted only by
yank - the guard belongs before the upload, `dist/` holding exactly this
version's sdist and wheel. Reproduced again on 0.16.0: the delete of a stale
wheel reported success and the file was still on disk at the next `ls`. The
cleanup that works is `mv` out of `dist/` into an untracked place outside the
repo, then `ls` - a delete that reports success proves nothing, and a
`dist-archive/` inside the repo is untracked noise on a pure-bump commit.

**Install-verify: poll, then `--refresh`, then force-install, then read the
version from the tool venv's own python at a neutral cwd.** The index can
serve the new version on the first poll while uv's resolver still reports "no
version" (a stale CDN edge); `UV_NO_CACHE=1` alone does not clear it,
`--refresh` on top does. `uv tool upgrade` may falsely report "Nothing to
upgrade", so the install is `--force`. Read the version with
`importlib.metadata` from the venv's own interpreter run outside the repo - a
cwd holding a stale `*.egg-info` reports that instead - and grep the shipped
fix markers in the installed tree, because metadata alone does not prove the
code moved. For an extraction change the markers are not enough on their own:
run the *installed* CLI over a workspace that only the new lane can reach (a
root `.mcp.json` and nothing else, for 0.16.0) and read the entries it emits.

**A bump with no tracked payload is not a release - not tagged, not
published.** Precedent 0.15.8: the version moved in all three carriers, but
the only functional change - the Hermes-compatible `command` form - sat in the
gitignored root `mcp.json`, so no tracked payload rode the bump. `v0.15.8` was
never tagged and 0.15.8 never reached PyPI. Bump the carriers only when a
tracked payload rides with them; a version spent as a signal to a local tool is
a spent public contract, not a release. A spent number is never reused - the
next release takes the next number, so `v0.15.8` is not tagged and 0.15.8 not
published even if a real payload lands later.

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
- The closing summary line reads `Cataloged N scripts from M directories`
  whatever the entries actually are, so a root-config-only workspace prints
  `Cataloged 3 scripts from 0 directories` for three MCP cards (seen on the
  0.16.0 install-verify). The catalog has never held only scripts - the skill
  lane predates this - so the word is wrong, not new. One word to fix
  (`entries`); it rides the next release rather than spending a version number
  on a print string, and until then the line is not a machine-readable count of
  any one kind.
- An MCP server card carries only what a manifest holds: the server's name and
  its transport. The description is the generated `MCP server <name> (<type>).`
  and the tags are the name split on `-`, so a card is found by searching for
  the server, not for what the server does. The tool names live in the host's
  own description cache, which is host-specific, is written after connect, and
  is not a manifest - reading it would be extraction from a place this package
  does not own. Measured against the station catalog (1457 entries, 19 cards):
  twelve capability-phrased queries with the server name withheld put `0` of 12
  cards in the top 10 and 2 of 12 in the top 20, both at rank 13. A card is a
  pointer - this server exists, here is how to start it, here is whether it is
  switched off - not a capability record, and capability discovery still runs
  through the script and skill lanes. The `type` filter is not the gap:
  `application/mcp-server-card+json` returns all 19 cards when the text matches
  them and correctly returns none when it does not, the filter being an exact
  string match applied on top of scoring rather than instead of it.
- The MCP front reads the catalog and its inspect sidecar from disk on every
  call, inside `call_tool`, instead of holding the parsed catalog in the server
  process. A recatalogize therefore reaches an already-mounted server with no
  host restart - verified live, a server started before the catalog was
  rewritten serving the rewritten entries on the next call. The cost is one
  read per call of a ~1.8 MB file against a scorer already linear in the same
  entries. It also moves the failure: a corrupt or half-written catalog
  surfaces as `catalog unreadable` on the next call rather than at startup,
  which is the right place for it, since the file belongs to whatever
  regenerates it and not to the server serving it.

## Not doing

Signing (did:web, JWS, `trustManifest`, attestations), vector search,
Postgres, access policies, and a public hosted registry. Those are the
territory of the large registries and of OpenARD; the value here is turning a
folder that already works into a valid catalog. Also out: parsing JS argument
libraries, npm `scripts` and workspaces, a hand-rolled parser for any format
that the standard library already reads, merging two manifests in one
workspace, and reading a host's post-connect description cache to put tool
names into a server card.
