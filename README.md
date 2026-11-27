# routeros-dlc

把 [v2fly/domain-list-community](https://github.com/v2fly/domain-list-community) 的清單
（預設 `data/github`）變成 RouterOS 可**自動更新**的域名 address list。

## 機制

- `generate.py <list>`：遞迴解析 `include:`，去重後輸出 `dist/<list>.rsc`。
- 每個域名一條：
  ```ros
  /ip dns static add name=github.com type=FWD address-list=github match-subdomain=yes \
      ttl=1d comment="dlc:github"
  ```
  dlc 的 `full:` 條目（精確域名）不加 `match-subdomain=yes`；一般條目涵蓋全部子網域，
  所以 `api.github.com`、`codeload.github.com`、`raw.githubusercontent.com` 都會被收到。
- LAN 裝置經 RouterOS 解析這些域名時，RouterOS 把答案寫進 `/ip firewall address-list`
  （AAAA 則進 `/ipv6 firewall address-list`），動態條目的 comment 是 `created for <name>`。
  導流規則照舊用 `dst-address-list=github`。
  ```ros
  /ip firewall address-list print where list=github
  ```
- `.rsc` 的第一條指令按 `comment="dlc:<list>"` 逐筆刪掉上一版再 `add`，
  所以 `/import` 是**全量替換**、可重複執行（`find` 沒命中也不會報錯中止 import）。
- 需要 **RouterOS 7.16 以上**：7.15.3（含）之前 `type=FWD` + `address-list=` 的 dynamic
  IP 條目不會被填入（forum #178553，7.16rc4 起正常）。7.24.5 實測可用。

## RouterOS 端安裝（一次）

```ros
/import file-name=setup-github.rsc      # 建立 script dlc-github + scheduler dlc-github
                                        # 並設 /ip dns address-list-extra-time=1h
/system script run dlc-github           # 立即更新一次
```

若 router 上已有**手動維護**的同名條目（例如舊的 70 條 `type=FWD address-list=github`），
先接手再跑排程，否則兩份域名條目會並存：

```ros
/ip dns static remove [find where address-list=github]
```

驗證：

```ros
/ip dns static print where comment="dlc:github"
/ip firewall address-list print where list=github
/log print where topics~"script"
```

想先驗語法不套設定：把清單檔抓下來後 `/import file-name=github.rsc verbose=yes dry-run`。

## 自動更新

- `.github/workflows/update.yml`：每天 03:17（台北）重新產生 `dist/*.rsc` 並 push；
  條目數少於 20 就中止，不會推出空清單。
- RouterOS scheduler `dlc-github`：每天 03:15 執行 `dlc-github` script：
  `/tool fetch` → 確認暫存檔存在且 ≥512 bytes → `/import` → 刪檔。
  RouterOS script 沒有 `try/catch`（也沒有 `:onerror`），所以判準是「檔案在不在、夠不夠大」；
  下載失敗或拿到截斷的檔案就不 import，**現有清單保持不動**。
- fetch 預設 `check-certificate=no`。同一台 router（RB450Gx4、ROS 7.24.5）實測
  `check-certificate=yes` 直接失敗：`SSL: ssl: no trusted CA certificate found (6)`，
  內建 trust store（`/certificate settings` 的 `builtin-trust-store=default`）不含 GitHub raw 的 CA。
  要驗憑證就手動匯入 CA bundle 後用 `./generate.py ... --check-cert yes`；
  升級 RouterOS 也有可能把 CA 補齊。下載的是公開域名清單，不驗憑證的風險主要是內容被竄改。
- 為什麼要在外部產生 `.rsc`，而不是讓 router 自己抓 dlc 原始檔：
  `/tool fetch output=user` 讀進 script 的內容約有 **64 KB 上限**（更大會 `ERROR parsing http: too big field size`），
  而 dlc 需要展開 `include:`、去掉 `full:`／`@attrs` 才能用；大規模 IP 來源（如 `api.github.com/meta`，
  約 250 KB、8000+ 網段）也只能在外部先轉檔。

## 已知限制

- 只有把 RouterOS 當 DNS 的裝置會被填進清單。會繞過的情形：瀏覽器 DoH、手機 Private DNS、
  **Tailscale MagicDNS**（客戶端 DNS 變成 `100.100.100.100`，查詢根本不到 router）。
  需要 `/ip dns set allow-remote-requests=yes`，並確認 DHCP 下發的 DNS 是 router；
  要強制收攏可在 `/ip firewall nat` 加 `action=redirect to-ports=53`。
- 已存在的 DNS cache 答案不會觸發 FWD 條目，裝完清單後先做一次 `/ip dns cache flush`。
- 第一次連線必然不命中（要有解析才有 IP），表現為「第一次連不上、重試就好」。
- 更新瞬間舊的動態 IP 條目會被清掉，要等裝置重新解析才回填；setup 檔已設
  `/ip dns set address-list-extra-time=1h`（預設 `0s` 會讓條目一過期就退回直連）。
- `/import` 不是交易性的：萬一 import 中途報錯，開頭的清除指令已生效，清單會缺一角，
  下一輪排程自動補回。所以先 `/import file-name=... verbose=yes dry-run` 驗語法。
- 排程只認 `comment="dlc:<list>"`。手動加的條目請用別的 comment（`manual`、`github-meta`），
  否則不會被更新；反之舊的 `comment=v2fly-github` 條目不會被清掉，要先跑一次接手指令。
- dlc 的 `regexp:`／`keyword:` 條目不支援（`data/github` 內沒有；出現時會印 warning 略過）。
- `@telemetry` 屬性只標在 comment 上、不會被排除：`github.com`、`githubusercontent.com`
  開了 match-subdomain，其子域名本來就會被涵蓋。
- IPv6 要另外在 `/ipv6 firewall mangle`、`/ipv6 route` 做對應規則，清單檔本身兩個 family 共用同一個 list 名稱。
- 清單只是「目標」，不包含導流規則。mangle 的 `mark-connection` → `mark-routing` 寫法有首包時序陷阱
  （SYN 沒被標到會造成同一連線中途換路），見 `../docs/warp-deployment-report.md` §6.5.1。

## 產生其他清單

```bash
./generate.py telegram -o dist/telegram.rsc
./generate.py github --ros-list wg-cf-ips --tag "dlc:github" --mode name   # 域名直接進 firewall list
./generate.py github -o dist/github.rsc --url <下載 URL> --setup router/setup-github.rsc
./generate.py github -o dist/github.rsc --setup router/setup-github.rsc \
    --url <下載 URL> --check-cert yes --start-time 03:15:00 --interval 12h
```

`--check-cert yes` 只在你已經把 CA 匯進 `/certificate` 時用，否則排程每次都會 fetch 失敗（見上節）。
要 CI 一併維護更多清單，把它們加進 `.github/workflows/update.yml` 的 `LISTS`（空白分隔），
每條清單會各別產生 `dist/<list>.rsc` 與 `router/setup-<list>.rsc`，各自一個 script/scheduler。

`--mode name` 只適合「只要精確域名」的情況：不涵蓋子網域，CDN 站點會漏 IP，故不建議用於 github。
