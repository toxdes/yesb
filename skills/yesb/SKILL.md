---
name: yesb
description: Configure, build, validate, and publish application releases with the toxdes/yesb toolkit. Use when a project needs release.toml, a Dockerfile, Debian or RPM repositories, AUR packages, direct release artifacts, GitHub releases, Homebrew taps, optional Docker images, checksums, Cloudflare R2 uploads, or Cloudflare cache operations.
---

# yesb releases

```sh
uvx yesb@<version> <command>           # the version release.toml pins
```

Never add yesb to the project's dependencies.

## Set up a project

1. Inspect the binary, version source, assets, architectures, and runtime
   dependencies.
2. Write `release.toml` with `yesb init --yes --description ... --targets ...`.
   Its output lists the next steps. Keys:
   [release-toml.md](references/release-toml.md).
3. End the Dockerfile with the files to install, at their installed paths:

   ```dockerfile
   FROM scratch
   COPY --from=app /app/myapp /usr/bin/myapp
   COPY packaging/myapp.desktop /usr/share/applications/
   ```

4. Run `yesb check`, `yesb build`, `yesb lint`.

Rules:

- Derive dependencies from the built binary. Never invent them.
- Leave libraries out of `[rpm].requires`. RPMs find them.
- Add `[apk]` only when the binaries are static or built against musl.
- Fix lint findings. Override only with a reason a reviewer accepts.
- Keep secrets out of `release.toml`, build arguments, and output.

## Publish

Confirm the exact targets with the user first.

```sh
yesb --env FILE plan TARGET...         # exit 0: none, 2: changes, 1: blocked
yesb --env FILE publish TARGET...      # direct github apt rpm apk docker aur homebrew
```

- Never pass `--allow-unsigned` unless asked.
- Set `GPG_KEY_ID` for `yesb build`, which signs RPMs.
- Set `APK_PRIVATE_KEY_FILE` for `yesb build`, which signs apks.
- Published files never change. Bump the version to republish.

| Variable | Used by |
|---|---|
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_ENDPOINT_URL`, `AWS_BUCKET` | `direct`, `apt`, `rpm`, `apk` |
| `GPG_KEY_ID`, `GPG_PASSPHRASE` | `build`, `apt`, `rpm` |
| `APK_PRIVATE_KEY_FILE` | `build`, `apk` |
| `GH_TOKEN` or `GITHUB_TOKEN` | `github` |

## Helper images

- Leave `helper_image` unset to use this yesb version's images.
- A custom image is pinned by digest and built from the same yesb version.
- Push only with the user's permission.
- Never mount keys, sockets, or credentials into a helper.

## Migrate from the submodule

1. Record the old build's file list and package contents.
2. `git rm yesb`, then add `yesb = "<version>"` to `release.toml`.
3. Fix each key `yesb check` reports:
   - `[[release.artifacts]]` becomes `tar.<arch>` IDs or `[artifacts.<id>]`.
   - List uploads in `[direct].artifacts`.
   - AUR `-bin` or Homebrew with both `[direct]` and `[github]`: add `[downloads] from = "direct"`.
4. Replace the packaging stage with a last stage that copies the binary to
   `/usr/bin/` and each `[[package.assets]]` `source` to its `dest`.
5. Replace scripts:

   | Before | After |
   |---|---|
   | `build_all.py` | `yesb build` |
   | `release_<target>.py` | `yesb publish <target>` |
   | `--dry-run` | `yesb plan` |
   | `--serve` | `yesb serve apt` |
   | `cf_purge_cache.py HOST` | `yesb cache purge HOST` |

6. Rebuild and compare with step 1.
