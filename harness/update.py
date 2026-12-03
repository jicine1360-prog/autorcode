#!/usr/bin/env python3
"""autorcode / autormini 자기 업데이트 — 터미널에서 한 명령으로.

설치 방식이 "git clone → 심링크(install.sh) 또는 .cmd 셸(install.ps1)" 이므로,
업데이트의 실체는 **저장소에서 git fetch + pull** 이다. 파이썬 패키지를 pip 로
설치한 경우(사이트패키지에 설치됨)만 pip 경로로 우회한다.

CLI(`autorcode update`)와 TUI(`/update`)가 이 모듈 하나를 공유한다.
표준 라이브러리만 쓴다.
"""
import os
import re
import subprocess

_HERE = os.path.dirname(os.path.realpath(__file__))
REPO_URL = "https://github.com/jicine1360-prog/autorcode.git"


# ---------------------------------------------------------------- git 감싸기
def _git(*args, cwd=None, timeout=120):
    """git 실행 → (returncode, stdout). git 없거나 타임아웃이면 rc=None."""
    try:
        p = subprocess.run(["git", *args], cwd=cwd, timeout=timeout,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except FileNotFoundError:
        return None, "git 을 찾을 수 없습니다"
    except Exception as e:                       # 권한·타임아웃 등
        return None, str(e)
    out = (p.stdout or b"").decode("utf-8", "replace").strip()
    return p.returncode, out


def _git_path():
    from shutil import which
    return which("git")


# ---------------------------------------------------------------- 설치 위치
def repo_root(start=None):
    """harness 패키지에서 위로 올라가 .git 이 있는 저장소 루트를 찾는다. 없으면 None."""
    d = os.path.dirname(_HERE) if start is None else os.path.abspath(start)
    for _ in range(12):
        if os.path.isdir(os.path.join(d, ".git")) or \
           os.path.isfile(os.path.join(d, ".git")):   # worktree/서브모듈
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


def is_site_packages(path=None):
    """harness 패키지가 site-packages 안에 있으면 True — pip 설치로 본다."""
    p = os.path.realpath(path or _HERE)
    return ("site-packages" in p) or ("dist-packages" in p)


def local_version(root=None):
    """버전 읽기 — git clone 설치면 저장소의 pyproject.toml 이 기준, pip 설치는 metadata."""
    bases = [b for b in ((root or os.path.dirname(_HERE)), os.path.dirname(_HERE)) if b]
    for base in bases:
        try:
            txt = open(os.path.join(base, "pyproject.toml"), encoding="utf-8").read()
            m = re.search(r'^\s*version\s*=\s*["\']([^"\']+)["\']', txt, re.M)
            if m:
                return m.group(1)
        except OSError:
            continue
    try:
        from importlib import metadata
        v = metadata.version("autorcode")
        if v:
            return v
    except Exception:
        pass
    return "?"


def _default_branch(root):
    """origin/HEAD → 없으면 현재 브랜치 → 최종 main."""
    rc, out = _git("symbolic-ref", "--short", "refs/remotes/origin/HEAD", cwd=root)
    if rc == 0 and out:
        return out.split("/")[-1]
    rc, out = _git("rev-parse", "--abbrev-ref", "HEAD", cwd=root)
    if rc == 0 and out and out != "HEAD":
        return out
    return "main"


def _remote_url(root):
    rc, out = _git("remote", "get-url", "origin", cwd=root)
    return (out or "").strip() if rc == 0 else ""


# ---------------------------------------------------------------- 핵심
def status(root=None, fetch=True):
    """현재 설치 상태 — {'kind': ..., } 로 돌려준다. 화면 출력은 호출자가 한다.

    kind: ok | no-git | not-a-repo | detached | dirty | diverged | error
    """
    root = root or repo_root()
    info = {"root": root, "version": local_version(root)}
    if not _git_path():
        info["kind"] = "no-git"
        return info
    if not root:
        if is_site_packages():
            info["kind"] = "pip"
        else:
            info["kind"] = "not-a-repo"
        return info

    if fetch:
        rc, out = _git("fetch", "--quiet", "origin", cwd=root, timeout=180)
        if rc != 0:
            info["kind"] = "error"
            info["error"] = out
            return info

    rc, branch = _git("rev-parse", "--abbrev-ref", "HEAD", cwd=root)
    if rc != 0 or branch == "HEAD":
        info["kind"] = "detached"
        return info
    db = _default_branch(root)
    info.update(branch=branch, target=db,
                head=_git("rev-parse", "--short", "HEAD", cwd=root)[1],
                version=local_version(root))

    rc, behind = _git("rev-list", "--count", f"HEAD..origin/{db}", cwd=root)
    rc2, ahead = _git("rev-list", "--count", f"origin/{db}..HEAD", cwd=root)
    info["behind"] = int(behind) if rc == 0 and str(behind).isdigit() else -1
    info["ahead"] = int(ahead) if rc2 == 0 and str(ahead).isdigit() else 0
    info["upstream_url"] = _remote_url(root)

    rc, dirty = _git("status", "--porcelain", "-uno", cwd=root)
    info["dirty"] = bool(dirty) if rc == 0 else False

    if info.get("behind", 0) < 0:
        info["kind"] = "error"
        info.setdefault("error", f"origin/{db} 를 아직 fetch 하지 못했습니다")
    elif info["ahead"] > 0 and info["behind"] > 0:
        info["kind"] = "diverged"
    else:
        info["kind"] = "ok"          # dirty 여부는 'dirty' 플래그로만 노출
    return info


def apply_update(root=None, check_only=False, stash=False, on_line=None, info=None):
    """저장소를 최신으로 당긴다. status() 의 dict 에 'applied'/'result' 를 더한다.

    on_line(str) 를 주면 TUI 등이 진행 한 줄씩 받는다.
    info 에 이미 status() 결과를 주면 fetch 를 생략한다(CLI 의 중복 조회 방지).
    """
    def say(msg):
        if on_line:
            try:
                on_line(msg)
            except Exception:
                pass

    root = root or (info or {}).get("root") or repo_root()
    info = info if info is not None else status(root=root, fetch=True)
    kind = info.get("kind")

    # pip 설치분 — 저장소가 없으니 pip 으로 올린다
    if kind == "pip":
        info["applied"] = False
        if check_only:
            info["result"] = "check"
            return info
        import sys
        say("pip 설치분 — pip 로 업그레이드합니다")
        p = subprocess.run([sys.executable, "-m", "pip", "install", "-U", "autorcode"],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = (p.stdout or b"").decode("utf-8", "replace")
        info["applied"] = (p.returncode == 0)
        info["result"] = "updated" if info["applied"] else "fail"
        info["output"] = out[-2000:]
        return info

    # 로컬 변경 + 원격 새 커밋 + --stash 미지정 → 정책상 중단 (--check 는 상태 표시만)
    if kind == "ok" and not check_only and info.get("dirty") and info.get("behind", 0) > 0:
        if stash:
            kind = "ok"
        else:
            info["kind"] = kind = "dirty"
    if kind != "ok":
        info["applied"] = False
        return info
    if check_only:
        info["applied"] = False
        info["result"] = "check"
        return info

    root = info["root"]
    stash_needed = bool(info.get("dirty")) and bool(stash)
    if stash_needed:
        say("로컬 변경 임시 보관(stash) 중…")
        rc, out = _git("stash", "push", "-m", "autorcode-update", cwd=root)
        if rc != 0:
            info["kind"] = "error"
            info["error"] = out
            info["applied"] = False
            return info

    say(f"git pull — origin/{info['target']}")
    rc, out = _git("pull", "--ff-only", "origin", info["target"], cwd=root, timeout=300)
    if rc != 0:
        if stash_needed:
            _git("stash", "pop", cwd=root)
        info["kind"] = "error"
        info["error"] = out
        info["applied"] = False
        return info

    if stash_needed:
        say("로컬 변경 복원(stash pop) 중…")
        rc2, out2 = _git("stash", "pop", cwd=root)
        info["stash_conflict"] = (rc2 != 0)
        if rc2 != 0:
            info["stash_note"] = out2

    after = _git("rev-parse", "--short", "HEAD", cwd=root)[1]
    info["applied"] = True
    info["result"] = "updated" if after != info.get("head") else "up-to-date"
    info["head"] = after
    info["new_version"] = local_version(root)
    # 무엇이 바뀌었는지 한눈에 — 마지막 커밋 제목
    info["last_commit"] = _git("log", "-1", "--pretty=%h %s", cwd=root)[1]
    return info


# ---------------------------------------------------------------- 출력 (CLI)
def _say(msg=""):
    print(msg, flush=True)


def run_cli(check_only=False, stash=False, prog="autorcode"):
    """``autorcode update`` / ``autormini update`` 의 실제 동작. 종료코드를 반환한다."""
    st = status()
    if st.get("kind") in ("ok", "dirty", "diverged"):
        _say(f"설치 위치: {st.get('root')}")
        _say(f"브랜치   : {st.get('branch')} · 현재 {st.get('head', '?')} · "
             f"버전 {st.get('version', '?')} · 원격 {st.get('behind', 0)}개 뒤")
    info = apply_update(check_only=check_only, stash=stash, on_line=_say, info=st)
    kind = info.get("kind")
    root = info.get("root")

    if kind == "no-git":
        _say("[오류] git 이 없습니다 — 설치가 필요해요.")
        _say("  Ubuntu/Debian: sudo apt-get install -y git")
        _say("  macOS        : xcode-select --install")
        _say("  Windows      : https://git-scm.com/download/win")
        _say("  (git 없이 쓰려면 저장소 폴더를 다시 git clone 하거나 zip 으로 받아 교체)")
        return 1
    if kind == "not-a-repo":
        _say("[오류] git 저장소에서 실행 중인 게 아니에요 — 자동 업데이트 불가.")
        _say(f"  현재 코드 위치: {os.path.dirname(_HERE)}")
        _say("  저장소를 clone 해서 설치했다면 install.sh 를 그 폴더에서 다시 실행하세요:")
        _say(f"    git clone {REPO_URL} && cd autorcode && bash install.sh")
        return 1
    if kind == "pip":
        _say(f"설치 위치: {os.path.dirname(_HERE)}  ·  pip 설치분 (버전 {info.get('version', '?')})")
        if check_only:
            _say("  새 버전 확인·적용:  python -m pip install -U autorcode")
            return 0
        if info.get("applied"):
            _say("[ok] pip 업그레이드 완료. 종료 후 다시 실행하면 새 버전입니다.")
            _say(info.get("output", "").strip()[-800:])
            return 0
        _say("[오류] pip 업그레이드 실패 — 다음 명령을 직접 실행하세요:")
        _say("  python -m pip install -U autorcode")
        _say((info.get("output") or "").strip()[-800:])
        return 1
    if kind == "detached":
        _say("[오류] 현재 브랜치가 아닌 상태(detached HEAD) — 자동 업데이트를 멈춥니다.")
        _say("  해결: git checkout main  (또는 autormini 를 다시 실행한 설치로 git checkout main)")
        return 1
    if kind == "diverged":
        _say(f"[오류] 로컬 커밋 {info.get('ahead')}개와 원격 최신이 갈라져 있어요 — 자동 병합하지 않습니다.")
        _say(f"  저장소: {root} · 브랜치 {info.get('branch')}")
        _say("  직접 정리: git log origin/%s..HEAD  확인 후 git rebase origin/%s" % (
            info.get("target"), info.get("target")))
        return 1
    if kind == "dirty":
        _say("[오류] 저장소에 안 저장된 변경이 있어서 업데이트를 멈췄습니다.")
        _say(f"  저장소: {root}")
        _say("  확인:   git status")
        _say(f"  계속하기:  {prog} update --stash   (임시 보관 후 복원)")
        _say(f"            또는  git stash  후  {prog} update")
        return 1
    if kind == "error":
        _say("[오류] 업데이트 실패 — 네트워크/저장소 상태를 확인하세요.")
        _say(f"  저장소: {root}")
        _say("  원인: " + (info.get("error") or "").strip().replace("\n", "\n  "))
        return 1

    # kind == ok
    behind = info.get("behind", 0)
    ver = info.get("version", "?")
    if check_only:
        if behind <= 0:
            _say("[ok] 이미 최신입니다 — 새 버전 없음")
            return 0
        note = " (로컬 변경 있음 — update 시 --stash 필요)" if info.get("dirty") else ""
        _say(f"[확인] 새 버전 있음 — 원격 커밋 {behind}개 뒤{note}. 적용:  {prog} update")
        return 0

    if info.get("result") == "up-to-date":
        _say(f"[ok] 이미 최신입니다 (버전 {ver}). 바뀐 것 없음.")
        return 0

    _say(f"[ok] 업데이트 완료 — {info.get('new_version', ver)} ({info.get('head', '?')})")
    if info.get("last_commit"):
        _say(f"     마지막 커밋: {info['last_commit']}")
    if info.get("stash_conflict"):
        _say("[주의] 임시 보관했던 로컬 변경을 자동 복원하지 못했습니다 — git stash list 확인")
    elif info.get("dirty"):
        _say("[ok] 로컬 변경을 stash 후 복원했습니다")
    _say("")
    _say("TUI/REPL 을 켜둔 터미널은 종료(exit) 후 다시 실행하세요 — 새 코드가 적용됩니다.")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(run_cli(check_only="--check" in sys.argv[1:],
                     stash="--stash" in sys.argv[1:]))
