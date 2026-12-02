---
name: yesb
description: Configure, build, validate, and publish application releases with the toxdes/yesb toolkit. Use when a project needs release.toml, a compatible Dockerfile packaging stage, Debian or RPM repositories, AUR packages, direct release artifacts, Homebrew taps, optional Docker images, checksums, Cloudflare R2 uploads, or Cloudflare cache operations.
---

# Yesb releases

Yesb is a command-line tool installed from PyPI; it is not part of the
application's dependencies. Keep application metadata and build decisions in
the application repository; do not customize Yesb unless the user is changing
the toolkit itself.

Run the version pinned in `release.toml`:

```sh
uvx yesb@<version> <command>       # or: pipx install yesb==<version>
```

Never add Yesb to the project's own dependencies (`uv add`, requirements files,
`pyproject.toml`).

## Prepare a project

1. Inspect the project language, build commands, binary output, version source,
   assets, supported architectures, package dependencies, and existing
   Dockerfile before editing.
2. Create or update the project-root `release.toml`. Its first line pins Yesb:
   `yesb = "<version>"`. Read [release-toml.md](references/release-toml.md) for
   the supported schema; unknown keys are errors.
3. Create or adapt the Dockerfile so its final stage contains only the files
   copied from the packaging stage's `/output` directory. Preserve the
   application's normal development or runtime targets where practical.
4. Make the build architecture-aware with Docker's `TARGETARCH`. Accept
   `VERSION` and `GIT_SHA`; use them in the application build when supported.
   Ensure the active Buildx builder already supports every requested platform;
   configure QEMU/binfmt explicitly when cross-platform emulation is needed.
5. Validate, then build from the project root:

   ```sh
   yesb check
   yesb build
   yesb lint
   ```

   Use `yesb -C DIR` when invoked elsewhere.
6. Verify `dist/` holds a `.deb` per platform when `[deb]` exists, an `.rpm`
   per platform when `[rpm]` exists, every referenced `tar.*` and `appimage.*`
   ID, and every `[artifacts.<id>]` file, plus matching `.sha256` entries and
   `SHA256SUMS`. Declared files may be Linux, Windows, macOS, or any other type.
   RPM files use `package-version-release.arch.rpm`. Package architectures
   follow `[build].platforms`; supported platforms are `linux/amd64` and
   `linux/arm64`.

Fix lint findings in the project before overriding them. An override needs a
reason a reviewer would accept, such as a deliberately static binary.

Never invent package dependencies. Derive them from the built executable and
the project's documented runtime requirements. Keep secrets out of
`release.toml`, Docker build arguments, tracked env files, and command output.

## Dockerfile contract

Use a multi-stage build. Build the application in an architecture-appropriate
stage, then use a Linux packaging stage that:

- copies the binary and configured assets under `/build`;
- declares `ARG TARGETARCH`;
- provides `python3`, `dpkg-deb`, `rpmbuild`, and `tar`;
- runs the packager that `yesb build` passes as the `yesb` build context:

  ```dockerfile
  COPY --from=yesb / /yesb/
  RUN python3 /yesb/package.py
  ```

- ends with a scratch stage that copies the contents of `/output` to `/`.

`yesb build` resolves release.toml on the host and hands `package.py` a
generated `package-spec.json`; the packaging stage needs no copy of
`release.toml` or the version file.

For AppImage output, list an `appimage.<arch>` ID in a destination and
provide `ldd`, `glib-compile-schemas`, `mksquashfs`, and
`/usr/local/share/appimage-runtime`. A requested AppImage fails the build when
the runtime is missing.

## Validate repositories

Show what publishing would change without writing anything:

```sh
yesb plan apt rpm                      # exit 0: no changes, 2: changes, 1: blocked
```

Use `yesb serve apt` or `yesb serve rpm` when the user wants to install-test a temporary local
repository. APT and RPM validation need Docker plus host GPG when signing.
Add `[hosting.apt]` or `[hosting.rpm]` to publish that repository, and configure
`[deb].helper_image` and `[rpm].helper_image` with published SHA-256-pinned
Debian/Fedora helpers. AUR publishing needs Git/SSH and its pinned
`[aur].srcinfo_helper_image`.

Buildx builds use the project's container image, independent of the host Linux
distribution. Check host executables for publishing rather than assuming
Ubuntu, Debian or Arch. APT/RPM repository tools run in their configured helpers;
private GPG keys, pinentry, SSH and uploads remain on the host. RPM signing uses
Yesb's per-run adapter; never export private keys or mount agents into helpers.

Use `yay -S myapp` for source builds of the tagged stable release, `myapp-bin`
for prebuilts, and `myapp-git` for development source. Configure a project-owned
`[aur].source_pkgbuild` with a fixed release tag and no `pkgver()` function.
The stable recipe uses the canonical name and has no self-provides/conflicts.
Keep `-bin` for prebuilt open-source packages. `yesb publish aur` publishes
every configured variant: `source_pkgbuild`, `git_pkgbuild`, and the binary
recipe when `[aur].binary = true`. Unchanged recipes are not pushed.

Generated AUR binary recipes provide the canonical package at `${pkgver}` and
conflict with its base name. Project-owned `-git` recipes must declare the same
relationships with an expanded version. Yesb validates their evaluated
`.SRCINFO` before committing or pushing. See the manifest reference for
`[aur].package_name`, `provides` and `conflicts` overrides.

APT and RPM repositories keep only the latest package version for the project
being published. Shared repositories for other projects are preserved while
their existing immutable package objects are reused rather than uploaded
again. Repository indexes and signatures are regenerated and uploaded on
each release, because they describe the current repository contents.

Publishing a version that already has a package object in R2 is rejected
before any repository changes are made. A permanent per-project, per-version
publication marker also prevents republishing a version after its old package
objects have been retired. To republish, bump the project version; there is
intentionally no overwrite switch for immutable release artifacts.

RPM publishing reads existing XML indexes and reuses metadata for unchanged
packages without downloading their payloads. This relies on immutable RPM
filenames. Missing or corrupt indexes fail before upload. Repository indexes,
signatures and public keys may refresh; versioned release artifacts may not.

## Publish

Treat publishing and cache purges as external state changes. Confirm that the
user intends the exact operation, verify artifacts and destination settings,
then publish only the requested targets:

```sh
yesb --env PATH publish TARGET...     # direct apt rpm docker aur homebrew
yesb --env PATH publish --all         # every configured target
yesb --env PATH cache purge HOSTNAME
```

Targets run in dependency order: direct downloads precede the AUR and Homebrew
recipes that reference them. `publish` without targets or `--all` is an error.

Docker image publishing is optional and independent of package, archive, R2,
Homebrew, and AUR publishing. The project owns the runtime Dockerfile and
configures `[docker]`; Yesb builds it with Buildx and pushes the version tag,
plus `latest` only when `publish_latest = true`. Docker credentials must be
configured outside the project manifest.

R2 publishing requires `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`,
`AWS_ENDPOINT_URL`, and `AWS_BUCKET`; `R2_REGION` defaults to `auto`. Signing is
enabled by `GPG_KEY_ID`, with optional `GPG_PASSPHRASE`. AUR publishing also
requires working SSH authentication to the configured AUR host. Homebrew
publishing requires Git credentials for its configured tap remote but does not
require R2 credentials. Production APT and RPM uploads refuse unsigned
publication unless the user explicitly requests `--allow-unsigned`.

For AUR publication, configure `[aur].srcinfo_helper_image` with a full
SHA-256-pinned helper image. Yesb delegates only `.SRCINFO` generation to that
isolated image. The AUR checkout is mounted read-only at `/input`; Yesb copies
`PKGBUILD` into a writable in-container tmpfs before invoking
`makepkg --printsrcinfo`, because `makepkg` requires a writable build
directory. Git/SSH and release uploads remain on the host. Do not mount SSH
keys, agent sockets, cloud credentials, or the Docker socket into the helper.

The helper can be published once to a trusted OCI registry and reused by
multiple projects. Build it from `docker/aur-helper.Dockerfile` with an explicitly
digest-pinned `archlinux:base-devel` base, push it, and record the resulting
image digest in each project's `release.toml`. Run `yesb publish aur` as the
normal release user so the helper receives that user's UID/GID.

Cache operations require `CF_API_TOKEN` and `CF_ZONE_ID`. Setting TTLs also
requires `CF_BROWSER_TTL` and `CF_EDGE_TTL`.

## Repository helper images

The project owns compilation and finished package creation. Do not introduce a
Yesb-controlled build pipeline. Projects may optionally reuse Yesb helper images.
Debian/Fedora helper Dockerfiles include pinned official bases and runtime code
only. Build locally before publication; publishing helper images still requires
explicit authorization. Publish AMD64/ARM64 variants and record the resulting
manifest digests in release.toml. Existing project manifests must add their helper
references; do not silently fall back to host dpkg/rpmsign/createrepo tools.

Host signing accepts only headers from the selected RPM inputs. The host verifies
returned package content and signatures, checks repository metadata and output
manifests, and rejects unsafe paths before signing or uploading. Unsupported RPM
header layouts fail closed. Never relax these checks to accommodate a helper.
See the README's APT/RPM helper section for protocol limits and image maintenance.

## Migrate from the Yesb submodule

1. Build once with the old submodule and record the file list and package
   contents (`dpkg-deb -c`, `rpm -qlp`, `tar -tzf`).
2. Remove the submodule: `git rm yesb`, then delete its `.gitmodules` entry.
3. Add `yesb = "<version>"` as the first line of `release.toml`. Run
   `yesb check` and fix every reported key: `[deb].architectures` and
   `[hosting.signing]` no longer exist; add `[aur].binary = true` when the
   project publishes a `-bin` package.
   Convert each `[[release.artifacts]]` entry: a `{project.id}_{version}_<arch>.tar.gz`
   name becomes the ID `tar.<arch>`; any other file becomes
   `[artifacts.<id>]` with `file` (formerly `name`) and `source`. List the IDs
   to upload in `[direct].artifacts`. With AUR `-bin` or Homebrew, add
   `[downloads] from = "direct"` and change `[[homebrew.archives]]` to
   `[homebrew.archives]` mapping `x86_64`/`arm64` to IDs.
4. In the packaging stage, replace copies of `yesb/package.py`,
   `release.toml`, and the version file with
   `COPY --from=yesb / /yesb/` and `RUN python3 /yesb/package.py`. Keep
   `ARG TARGETARCH`.
5. Replace script calls in docs, Makefiles, and CI:

   | Before | After |
   |---|---|
   | `./yesb/build_all.py` | `yesb build` |
   | `./yesb/release_<target>.py` | `yesb publish <target>` |
   | `release_<target>.py --dry-run` | `yesb plan <target>` |
   | `build_all.py --include-appimage` | an `appimage.<arch>` ID in `[direct].artifacts` |
   | `--project-root DIR` | `yesb -C DIR ...` |
   | `release_apt.py --serve` | `yesb serve apt` |
   | `release_aur.py --type ...` | `yesb publish aur` |
   | `cf_purge_cache.py HOST` | `yesb cache purge HOST` |

6. Run `yesb build` and compare the file list and package contents with step 1.
