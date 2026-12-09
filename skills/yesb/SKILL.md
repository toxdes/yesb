---
name: yesb
description: Add releases to a project and cut new versions with yesb. Use when the user wants to publish an app to apt, rpm, apk, AUR, Homebrew, GitHub releases, a download bucket, or Docker, or wants to make a release or bump a version in a project that has release.toml.
---

# yesb releases

Run yesb with the version that `release.toml` pins in `yesb = "<version>"`:

```sh
uvx yesb@<version> <command>
```

If `uv` is missing, stop and ask the user to install it.

A project without `release.toml` uses `uvx yesb@latest init`, which writes the
pin. Never add yesb to the project's dependencies.

Pick the task:

- No `release.toml`: [set up the project](#set-up-a-project).
- "make a release", "bump minor and release": [release](#release).
- A `yesb/` git submodule: [migrate](#migrate-from-the-submodule).

## Set up a project

1. Read the project before asking anything:
   - how it builds, the binary names, and other files it installs, such as man
     pages, completions, `.desktop` files, and icons
   - the Dockerfile and its stages, if any
   - the version source, `LICENSE`, and `git remote get-url origin`
   - which of amd64 and arm64 the build supports
   - how the binary links: `file BINARY`, `readelf -d BINARY | grep NEEDED`
2. Map the requested targets. Ask the user only for values you can't read
   from the project, in one message:

   | Request | `--targets` | Needs from the user |
   |---|---|---|
   | apt, Debian, Ubuntu | `apt` | bucket, its public `https://` URL |
   | rpm, Fedora, RHEL | `rpm` | same bucket and URL |
   | Alpine | `apk` | same bucket and URL; static or musl binaries |
   | AUR | `aur` plus `github` or `bucket` | AUR account with an SSH key |
   | Homebrew | `homebrew` plus `github` or `bucket` | tap `<owner>/tap`; a macOS build for macOS users |
   | GitHub releases | `github` | none; the remote names the repository |
   | downloads from a bucket | `bucket` | bucket and URL |
   | Docker | `docker` | image name, `Dockerfile.runtime` |
   | `curl \| sh` installer | `install_script` | none |

   AUR `-bin` needs both `amd64` and `arm64`. apt, rpm, and apk repositories
   can share one bucket.

3. Write `release.toml` without prompts. Pass every value from steps 1 and 2:

   ```sh
   uvx yesb@latest init --yes --targets apt,rpm,aur,github --platforms amd64,arm64 \
       --packages-url https://packages.example.com --stage build --binary /app/<app_name>
   ```

   `--stage` and `--binary` make init end the Dockerfile with the install
   stage. Init prints the next steps and a command that reproduces the answers.
   Key reference: [release-toml.md](references/release-toml.md).

4. Fill in what init doesn't ask:
   - Copy each installed file into the Dockerfile's last stage at its
     installed path:

     ```dockerfile
     FROM scratch
     COPY --from=build /app/<app_name> /usr/bin/<app_name>
     COPY packaging/<app_name>.1 /usr/share/man/man1/
     ```

   - `[deb].depends`: the Debian package of each `NEEDED` library. RPMs find
     libraries themselves. A static binary needs none.
   - `[apk]` only for static or musl binaries. For glibc binaries, add a musl
     build stage and set `[apk] stage`.
   - AUR `<app_name>` and `<app_name>-git` recipes are the project's own PKGBUILDs:
     `[aur.source] recipe` and `[aur.git] recipe`. `[aur.bin]` generates
     `<app_name>-bin`.
   - Homebrew: set `[artifacts.macos] source` to the archive the macOS build
     writes, so `yesb build` copies it.

5. Hand the user the key and credential setup. Never read or print private
   keys:

   ```sh
   gpg --quick-gen-key "<display_name> <releases@example.com>" rsa4096 sign never  # apt, rpm
   openssl genrsa -out apk.rsa 4096                                        # apk
   ```

   Local publishing reads an env file, such as `release.env`. Add it and
   `dist/` to `.gitignore`.

6. Verify:

   ```sh
   yesb --env release.env check   # tools, platforms, signing keys
   yesb build
   yesb lint                 # fix findings; override only with a reason
   yesb serve apt            # prints the docker commands for an install test
   ```

7. With GitHub, run `yesb ci init`. It writes a workflow and lists the
   secrets to set: `gh secret set NAME < FILE`. The workflow runs on pushed
   tags when `[github]` exists, and from `gh workflow run release.yml`.
8. Show the diff and commit with the user's approval. Then make the first
   release.

## Release

1. Check the tree is clean and on the default branch, up to date with its
   remote. Run `yesb check` and fix every error. A key warning is fine when CI
   holds the key.
2. Pick the version. Bump the part the user named. For "a new release" with no
   part, propose one from the commits since the last tag and confirm it:
   breaking change major, feature minor, otherwise patch. Pre-releases are
   `2.3.4-rc1`. No leading `v`.
3. Write the version to `[project].version_file`. Update other files that hold
   the old version, such as `Cargo.toml` or `package.json`, and their
   lockfiles. Add a changelog entry if the project keeps one.
4. Run `yesb build` and `yesb lint`.
5. Commit in the project's style, such as `release: 2.4.0`.
6. Publish. Confirm before pushing or publishing:
   - With `.github/workflows/release.yml`, push the commit and the tag
     `[github].tag` names. CI builds and publishes. Without `[github]`, start
     it with `gh workflow run release.yml`. Follow it with `gh run watch`.

     ```sh
     git tag v2.4.0 && git push origin HEAD v2.4.0
     ```

   - Without CI, push the commit, then:

     ```sh
     yesb --env release.env plan --all      # exit 0: no changes, 2: changes, 1: blocked
     yesb --env release.env publish --all
     ```

7. `plan --all` now exits 0. Install the new version once through the
   install script or a repository.

Published files never change. To fix a bad release, release a new version.
When a publish fails midway, `plan` blocks with "partially published" and
names the objects. Show them to the user; never delete published objects
without their approval.

## Rules

- Derive dependencies from the built binary. Never invent them.
- Never pass `--allow-unsigned` unless the user asks.
- Keep secrets out of `release.toml`, build arguments, output, and commits.
- Leave `[helper_images]` unset. A custom image is pinned by digest, built
  from the same yesb version, and pushed only with the user's permission.

| Variable | Used by |
|---|---|
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_ENDPOINT_URL`, `AWS_BUCKET` | `bucket`, `apt`, `rpm`, `apk` |
| `GPG_KEY_ID`, `GPG_PASSPHRASE` | `build` (signs RPMs), `apt`, `rpm` |
| `APK_PRIVATE_KEY_FILE` | `build` (signs apks), `apk` |
| `GH_TOKEN` or `GITHUB_TOKEN` | `github` |
| SSH agent with the AUR or tap key | `aur`, `homebrew` |

## Migrate from the submodule

1. Record the old build's file list and package contents.
2. `git rm yesb`, then add `yesb = "<version>"` to `release.toml`.
3. Fix each key `yesb check` reports. The Breaking section of
   [yesb's CHANGELOG](https://github.com/toxdes/yesb/blob/main/CHANGELOG.md)
   lists every change.
4. Replace the packaging stage with a last stage that copies each installed
   file to its path. Set file modes in an earlier stage with `install -Dm`.
   `COPY --chmod` also sets the mode of the directories it creates.
5. Give each non-Linux `[artifacts.<name>]` a `source`, or copy its file into
   `dist/` after `yesb build`. The build replaces `dist/`.
6. Replace scripts: `build_all.py` is `yesb build`, `release_<target>.py` is
   `yesb publish <target>`, `--dry-run` is `yesb plan`, `--serve` is
   `yesb serve apt`. Drop `cf_purge_cache.py`. Update docs, Makefiles, and
   links that name the old scripts or file names.
7. Run `yesb lint` and fix each finding. Common ones: set
   `[project] long_description` (lines under 80 characters) and
   `license_file`, add the libc package to `[deb].depends`, and drop library
   entries from `[rpm].requires`.
8. Rebuild and compare with step 1.
