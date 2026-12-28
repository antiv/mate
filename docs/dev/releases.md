---
title: Releases and maintenance branches
summary: How a release is cut from a tag, and how a patch for an older minor version is made on a release branch.
audience: dev
order: 74
covers:
  - .github/workflows/release.yml
  - .github/workflows/docker.yml
  - .github/workflows/ci.yml
  - CHANGELOG.md
  - shared/version.py
  - scripts/release_check/*.py
---

# Releases and maintenance branches

All development, including the next major version, happens on `main`. Contributors
always open pull requests against `main`. A release is a tag; nothing else has to be
done by hand.

## Cutting a release

1. In `CHANGELOG.md`, rename `## [Unreleased]` to `## [X.Y.Z] - YYYY-MM-DD` and add an
   empty `## [Unreleased]` above it. Set `VERSION` in `shared/version.py` to `X.Y.Z`: the
   server reports it on `/api/client/info`, and a test fails until it matches the
   changelog. Recompile `sandbox/requirements.lock` with the command in
   `sandbox/requirements.txt`: the monthly upgrade covers only `requirements.lock`. In
   `shared/test/test_migrations_on_database.py`, set `RELEASED` to the last
   migration, if there are new ones. Merge that.
2. Tag the merged commit and push the tag:

   ```bash
   git tag vX.Y.Z <commit>
   git push origin vX.Y.Z
   ```

The tag starts two workflows:

- **`release.yml`** takes the `## [X.Y.Z]` section of `CHANGELOG.md` at the tagged
  commit as the release notes, publishes the GitHub release and opens a thread for it in
  the Announcements discussion category. With no such section it fails and publishes
  nothing.
- **`docker.yml`** builds the image, starts it and checks `/health` and the
  [contract test's seed](contract-test-image.md), then pushes
  `ghcr.io/antiv/mate` for `linux/amd64` and `linux/arm64`, tagged `X.Y.Z` and `X.Y`.
  Then it does the same for the [sandbox](sandbox.md), `ghcr.io/antiv/mate-sandbox`, whose
  tests ran in CI. A package GitHub has just created is private: after the first push,
  make it public in its settings.

Both mark the release as the newest one (the GitHub release as *Latest*, the image as
`latest`) only if its tag is the highest final `vX.Y.Z` tag in the repository, by version
order. A patch for an older minor, or a pre-release such as `v2.0.0-rc1`, doesn't move
them.

## Check a release on a copy of production

Before tagging, run the release commit on a copy of a production database. The tests
start from an empty database, and an installation that has run for months has rows they
don't: old agents, encrypted keys, a few thousand sessions.

```bash
python -m scripts.release_check ~/prod.dump --model-key OPENROUTER_API_KEY \
  --image-model openrouter/google/gemini-3.1-flash-lite-image
```

The dump is a custom-format dump (`pg_dump -Fc`) of the PostgreSQL database. It stays
on the machine that runs the check. Nothing from it goes into the repository or CI. The
script needs Docker and Chromium (`playwright install chromium`), and runs from a
virtualenv with the release's `requirements.lock`. It:

1. **Takes the files of the commit**, `--ref` (`HEAD` unless given), with `git archive`
   into a temporary folder. Uncommitted changes and `.env` files aren't there.
2. **Restores the dump** into a PostgreSQL container on a free port of `127.0.0.1`. The
   server image has the version the dump was taken from (`postgres:15.8`), and
   `pg_restore` comes from the version of the `pg_dump` that wrote it, since an older
   `pg_restore` can't read a newer archive. `--postgres-image` and `--restore-image`
   change them, for example to an image that is already pulled. What `pg_restore` skips,
   such as another platform's roles, is counted and printed.
3. **Migrates the copy** with `shared/migrate.py run`, and prints the migrations it
   applied and how long they took.
4. **Turns off triggers, channel integrations and alert rules** in the copy, so it doesn't
   run a schedule, answer Slack or send an alert.
5. **Starts MATE** as `python auth_server.py` does, on `127.0.0.1` and free ports. Its
   environment has the copy's database, a throwaway `MATE_SECRET_KEY`, a sign-in of its
   own and the variables `--model-key` names, and nothing else of the shell. Keys stored
   with production's `MATE_SECRET_KEY` read as empty.
6. **Checks the clients' paths** with a personal access token it makes: `/v1/models`,
   `/list-apps` and `/auth/token`. With a model key it also calls each agent exposed as a
   model (or each `--agent`) through `/v1/chat/completions`, streams one, runs it through
   `/run_sse` with Basic auth and with a bearer token. It also chats through the widget,
   on a key it makes, with the first agent that has a widget key in the copy (another agent
   may refuse the widget's visitors), or with `--widget-agent`. Without a model key, it
   sends nothing to a model and says what it skipped. A provider's error, such as a 503
   from an overloaded model, fails the check it happened in.
7. **Checks agents of its own**, with a model key. Before the start it writes four agents
   into the copy, `release_check_root` with a tool, its sub-agent
   `release_check_helper`, `release_check_coder` with the code executor, and
   `release_check_calendar` with an MCP server that people sign in to, on the model of the
   first agent exposed as a model that has no endpoint of its own, or on `--model`. The agent must call its tool, hand over to the
   sub-agent and, with `--image-model`, edit an image. The third must run code in the
   [sandbox](sandbox.md) that leaves a file with the right content. For that the script builds
   the release's sandbox image as `mate-sandbox`, over the one a developer may have under that
   name, and starts MATE with `MATE_SANDBOX=docker`. The fourth uses a
   [connected account](connected-accounts.md) at a small service that the script itself runs
   on `127.0.0.1`: signed in, the person is asked to connect, connects through MATE's page
   and reads an event; a script with their password can't read it; a deletion runs only after
   the person approves it; disconnecting revokes the token. A real service's sign-in still has
   to be tried by hand. Then the script makes an
   [app key](../user/app-keys.md) for it, checks that the key reaches nothing else, and uses
   it for a streamed answer, `response_format`, a PDF, a tool of the app's own and
   `store: false`. The words the answers must have are random, so a model can't guess them.
8. **Signs in through the form** and opens every dashboard page. A page fails when it
   lands on `/login`, logs a console or script error, or MATE answers one of its requests
   with 400 or more. The form matters: Playwright's `http_credentials` sends Basic auth
   only after a 401, and the dashboard redirects to `/login` instead, so a check that uses
   them looks at the sign-in page thirty times.
9. **Starts MATE again on the LangGraph runtime**, on the same copy, and repeats step 7 with
   the same app key, which it then revokes. Production's agents are not called there: some
   types, such as `graph`, run on ADK only.
10. **Removes the container** and the temporary folder, also when a step fails. `--keep`
   keeps the folder, with the server's log, but never the database.

It exits with 1 if a check failed.

## Patch releases

While `main` holds only fixes since the last release, a patch release is cut from `main`
like any other.

When `main` has moved on (new features for the next minor, or work for the next major)
and an older minor still needs a fix, the patch is made on a release branch:

1. **Create the branch once**, from the last tag of that minor:

   ```bash
   git switch -c release/1.5 v1.5.0
   git push origin release/1.5
   ```

2. **Fix on `main` first.** Merge the fix to `main` as usual, then bring the same commit
   to the release branch through a pull request:

   ```bash
   git switch -c fix-1.5-something origin/release/1.5
   git cherry-pick -x <commit on main>
   ```

   A fix never lands only on the release branch, so the next release from `main` can't
   lose it. `-x` records which `main` commit it came from.

3. **Changelog.** On the release branch, add a `## [1.5.1] - YYYY-MM-DD` section. Add the
   same section to `CHANGELOG.md` on `main`, between `[Unreleased]` and the newer
   releases, so `main` keeps the full history.

4. **Tag on the release branch**: `git tag v1.5.1 origin/release/1.5`, then push the tag.
   The workflows run as for any release. The image gets `1.5.1` and moves `1.5`, and
   `latest` stays where it is.

CI runs on pushes to `main` and to `release/**`, and on every pull request whatever its
base, so a pull request to `release/1.5` is tested like one to `main`. The monthly
dependency upgrade (`dependency-upgrade.yml`) only targets `main`. A release branch gets
a dependency bump only when one is cherry-picked to it, for example a security fix.

## Which versions get patches

Only the newest minor version gets fixes. Once 1.6.0 is out, fixes ship as 1.6.x, and
`release/1.5` gets no more commits unless a fix is too urgent to wait for users to
upgrade. Delete a release branch only when you are sure no more patches will come from it.
The tags keep every released state either way.
