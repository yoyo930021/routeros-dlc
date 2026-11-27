#!/usr/bin/env python3
"""v2fly/domain-list-community -> RouterOS 設定檔產生器。

讀取 dlc 的 data/<list>（含 include: 遞迴解析），產生 RouterOS 的 .rsc：
每個域名一條 /ip dns static（type=FWD + address-list=），解析結果自動填進
/ip firewall address-list（子網域由 match-subdomain 涵蓋）。

用法:
    ./generate.py github                      # 印到 stdout
    ./generate.py github -o dist/github.rsc   # 寫檔
"""

import argparse
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone


def ensure_dir(path):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)


DLC_BASE = "https://raw.githubusercontent.com/v2fly/domain-list-community/master/data"

# dlc 域名格式（含 TLD label），不夠嚴謹但足以擋掉註解/關鍵字殘渣
DOMAIN_RE = re.compile(r"^(?=.{1,253}$)(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))+$")


class Entry:
    __slots__ = ("name", "exact", "attrs")

    def __init__(self, name, exact, attrs):
        self.name = name
        self.exact = exact
        self.attrs = attrs


def parse(text, source, warn):
    """回傳 (entries, includes)。"""
    entries, includes = [], []
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        attrs = []
        if "@" in line:
            line, _, rest = line.partition("@")
            line = line.strip()
            attrs = [a.strip() for a in rest.split() if a.strip()]
        # 域名本身可能含 '@'（不合法），partition 已足夠
        if line.startswith("include:"):
            includes.append(line[len("include:"):].strip())
            continue
        if line.startswith(("regexp:", "keyword:", "geosite:", "android:", "csv:")):
            warn(f"{source}:{lineno}: 略過不支援的條目 '{line}'")
            continue
        exact = line.startswith("full:")
        name = (line[len("full:"):] if exact else line).strip().lower().rstrip(".")
        if not DOMAIN_RE.match(name):
            warn(f"{source}:{lineno}: 略過非法域名 '{name}'")
            continue
        entries.append(Entry(name, exact, attrs))
    return entries, includes


def default_fetch(url):
    """url 沒有 scheme 就當作本地檔案路徑（離線重跑、測試用）。"""
    if "://" not in url:
        with open(url, encoding="utf-8") as fh:
            return fh.read()
    return urllib.request.urlopen(url, timeout=30).read().decode("utf-8")


def collect(list_name, base, warn, fetch=None):
    """遞迴解析 include，回傳 (dedup 後的 entries, 出現過的 include 名稱)。"""
    fetch = fetch or default_fetch
    seen_files, entries, visited_names = set(), [], []
    queue = [list_name]
    while queue:
        name = queue.pop(0)
        if name in seen_files:
            continue
        seen_files.add(name)
        url = f"{base}/{name}"
        try:
            text = fetch(url)
        except Exception as exc:                        # noqa: BLE001
            raise SystemExit(f"讀取 {url} 失敗: {exc}")
        parsed, includes = parse(text, name, warn)
        if name != list_name:
            visited_names.append(name)
        entries.extend(parsed)
        queue.extend(includes)

    # 同名若同時出現 plain 與 full，plain（含子網域）涵蓋 full，丢 full
    best = {}
    for e in entries:
        cur = best.get(e.name)
        if cur is None or (cur.exact and not e.exact):
            best[e.name] = e
    return sorted(best.values(), key=lambda e: (not e.exact, e.name)), visited_names


def stamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def preserve_stamp(path, text):
    """只有時間戳不同時沿用舊檔的時間戳，避免每天推出實質沒變化的 commit。

    「產生時間」對除錯有用，但不該是差異的來源；dlc 內容不變時讓 CI 走
    「內容沒有變化，不提交」那一支。
    """
    if not path or not os.path.exists(path):
        return text
    with open(path, encoding="utf-8") as fh:
        old = fh.read()

    def strip(lines):
        return [ln for ln in lines if "產生時間:" not in ln]

    old_lines = old.splitlines()
    new_lines = text.splitlines()
    if strip(old_lines) != strip(new_lines):
        return text
    kept = next((ln for ln in old_lines if "產生時間:" in ln), None)
    if kept is None:
        return text
    return "\n".join(kept if "產生時間:" in ln else ln for ln in new_lines) + "\n"


def menu_of(mode):
    return "/ip firewall address-list" if mode == "name" else "/ip dns static"


def clear_line(menu, tag):
    """逐筆刪掉上一版的條目。

    用 :foreach 而不是 `remove [find ...]`：find 沒有命中時後者會報錯，
    /import 就會停在第一列。find 回傳的是內部 id，刪除不會讓後續 id 失效。
    """
    return ':foreach lid in=[%s find where comment="%s"] do={%s remove $lid}' % (menu, tag, menu)


def render_fwd(entries, ros_list, tag, forward_to, ttl):
    lines = []
    for e in entries:
        comment = tag + "".join(f" @{a}" for a in e.attrs)
        parts = [f"name={e.name}", "type=FWD", f"address-list={ros_list}"]
        if not e.exact:
            parts.append("match-subdomain=yes")
        if forward_to:
            parts.append(f"forward-to={forward_to}")
        parts.append(f"ttl={ttl}")
        parts.append(f'comment="{comment}"')
        lines.append("/ip dns static add " + " ".join(parts))
    return lines


def render_name(entries, ros_list, tag):
    lines = ["# 注意: 此模式把域名直接寫進 firewall address-list，不涵蓋子網域，",
             "#       CDN/round-robin 站點（github 就是）會漏掉實際使用的 IP。",
             ""]
    for e in entries:
        comment = tag + "".join(f" @{a}" for a in e.attrs)
        lines.append(f'/ip firewall address-list add list={ros_list} address={e.name} comment="{comment}"')
    return lines


def render_setup(list_name, url, start_time, interval, mode, check_cert="no"):
    """一次性安裝檔：script + scheduler。

    RouterOS script 沒有 try/catch 或 :onerror，錯誤處理只能靠 :if 檢查。
    fetch 失敗時 /tool fetch 不會留檔，所以用「檔案存在且不小於 min-size」
    當作下載成功的判準——壞檔決不進 /import，避免開頭的清除指令把現有清單清空。
    """
    script = f"dlc-{list_name}"
    menu = menu_of(mode)
    other_cert = "yes" if check_cert == "no" else "no"
    return "\n".join([
        f"# setup-{list_name}.rsc — 一次性安裝：讓 RouterOS 每 {interval} 自動更新 {list_name} 域名清單",
        f"# 產生時間: {stamp()}",
        f"# 來源: {url}",
        f"# 手動觸發: /system script run {script}",
        f"# 檢查語法不套設定: /import file-name={script}-setup.rsc verbose=yes dry-run",
        f"# 移除安裝: /system scheduler remove {script}; /system script remove {script}",
        f"# 接手既有手動清單（只跑一次，之後交給排程）:",
        f"#   /ip dns static remove [find where address-list={list_name}]",
        f"#   /ip dns cache flush    # 讓舊的快取答案改走新的 FWD 條目",
        "",
        "/system script",
        f'add name={script} policy=read,write,test '
        f'comment="自動更新 dlc {list_name} 清單（{menu}）" source={{',
        f'    :local url "{url}"',
        f'    :local file "{script}.rsc"',
        "    :local minsize 512",
        "    :if ([:len [/file find name=$file]] > 0) do={",
        "        /file remove $file",
        "    }",
        f"    /tool fetch url=$url check-certificate={check_cert} dst-path=$file",
        "    :local fid [/file find name=$file]",
        "    :if ([:len $fid] > 0) do={",
        "        :local sz [/file get $fid size]",
        "        :if ($sz >= $minsize) do={",
        "            /import file-name=$file",
        "            /file remove $file",
        f'            :log info ("{script}: 清單已更新（" . $sz . " bytes）")',
        "        } do={",
        f'            :log warning ("{script}: 下載的檔案過小（" . $sz . " bytes），不 import，保留舊清單")',
        "            /file remove $file",
        "        }",
        "    } do={",
        f'        :log warning ("{script}: fetch 失敗，保留舊清單（可改 check-certificate={other_cert} 或更新 RouterOS）")',
        "    }",
        "}",
        "",
        "# dynamic IP 條目一過期就從 address-list 消失，流量會退回直連；拉長緩衝。",
        "/ip dns",
        "set address-list-extra-time=1h",
        "",
        "/system scheduler",
        f"add name={script} start-time={start_time} interval={interval} on-event={script} \\",
        f'    comment="自動更新 dlc {list_name} 清單"',
        "",
    ])


def main(argv=None):
    ap = argparse.ArgumentParser(description="dlc -> RouterOS .rsc")
    ap.add_argument("list", nargs="?", default="github", help="dlc data/ 下的清單名（預設 github）")
    ap.add_argument("-o", "--output", help="清單檔輸出路徑（預設 stdout）")
    ap.add_argument("--base", default=DLC_BASE, help="dlc data/ 的 base URL 或本地目錄")
    ap.add_argument("--ros-list", help="RouterOS address-list 名（預設同 dlc 清單名）")
    ap.add_argument("--tag", help='條目標記，用於清除舊條目（預設 "dlc:<list>"）')
    ap.add_argument("--mode", choices=("fwd", "name"), default="fwd",
                    help="fwd=/ip dns static FWD 條目（涵蓋子網域，預設）; "
                         "name=域名直接寫進 firewall address-list（不含子網域）")
    ap.add_argument("--forward-to", default="", help="FWD 上游 DNS（留空=沿用 /ip dns 的 upstream）")
    ap.add_argument("--ttl", default="1d", help="靜態條目 TTL（預設 1d）")
    ap.add_argument("--url", help="清單檔的下載 URL（要產生 setup.rsc 時必填）")
    ap.add_argument("--setup", help="另外產生一次性安裝檔（script + scheduler）到這個路徑")
    ap.add_argument("--start-time", default="03:15:00", help="排程 start-time（預設 03:15:00）")
    ap.add_argument("--interval", default="1d", help="排程間隔（預設 1d）")
    ap.add_argument("--check-cert", choices=("yes", "no"), default="no",
                    help="/tool fetch 的 check-certificate（預設 no：7.24.5 實測內建 "
                         "trust store 不含 GitHub raw 的 CA，yes 會整天更新失敗）")
    args = ap.parse_args(argv)

    def warn(msg):
        print(f"warning: {msg}", file=sys.stderr)

    ros_list = args.ros_list or args.list
    tag = args.tag or f"dlc:{args.list}"
    entries, includes = collect(args.list, args.base, warn)
    menu = menu_of(args.mode)

    if args.mode == "name":
        body = render_name(entries, ros_list, tag)
        notes = [f"# address-list={ros_list}  標記 comment=\"{tag}\""]
    else:
        body = render_fwd(entries, ros_list, tag, args.forward_to, args.ttl)
        notes = [f"# 機制: /ip dns static（type=FWD, match-subdomain）→ 解析結果寫進 "
                 f"address-list={ros_list}",
                 f"# 標記 comment=\"{tag}\"；動態 IP 條目由 LAN 裝置的解析產生，本檔不含 IP"]
    head = [f"# {args.list}.rsc — 由 v2fly/domain-list-community 的 data/{args.list} 產生",
            f"# 產生時間: {stamp()}  條目數: {len(entries)}",
            f"# include: {', '.join(includes)}" if includes else "# include: (無)",
            *notes,
            "# 本檔自帶清除舊條目，/import 即全量替換；先在 router 上跑",
            f"#   /import file-name={args.list}.rsc verbose=yes dry-run",
            "# 驗語法。"]
    text = "\n".join(head + ["", clear_line(menu, tag), ""] + body) + "\n"

    if args.output:
        text = preserve_stamp(args.output, text)
        ensure_dir(args.output)
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"寫入 {args.output}（{len(entries)} 條）", file=sys.stderr)
    else:
        sys.stdout.write(text)

    if args.setup:
        if not args.url:
            raise SystemExit("--setup 需要 --url（router 要下載的清單檔 URL）")
        ensure_dir(args.setup)
        setup_text = preserve_stamp(args.setup, render_setup(args.list, args.url, args.start_time,
                                                            args.interval, args.mode, args.check_cert))
        with open(args.setup, "w", encoding="utf-8") as fh:
            fh.write(setup_text)
        print(f"寫入 {args.setup}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
