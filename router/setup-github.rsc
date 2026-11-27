# setup-github.rsc — 一次性安裝：讓 RouterOS 每 1d 自動更新 github 域名清單
# 產生時間: 2026-11-27T16:25:31Z
# 來源: https://raw.githubusercontent.com/yoyo930021/routeros-dlc/main/dist/github.rsc
# 手動觸發: /system script run dlc-github
# 檢查語法不套設定: /import file-name=dlc-github-setup.rsc verbose=yes dry-run
# 移除安裝: /system scheduler remove dlc-github; /system script remove dlc-github
# 接手既有手動清單（只跑一次，之後交給排程）:
#   /ip dns static remove [find where address-list=github]
#   /ip dns cache flush    # 讓舊的快取答案改走新的 FWD 條目

/system script
add name=dlc-github policy=read,write,test comment="自動更新 dlc github 清單（/ip dns static）" source={
    :local url "https://raw.githubusercontent.com/yoyo930021/routeros-dlc/main/dist/github.rsc"
    :local file "dlc-github.rsc"
    :local minsize 512
    :if ([:len [/file find name=$file]] > 0) do={
        /file remove $file
    }
    /tool fetch url=$url check-certificate=no dst-path=$file
    :local fid [/file find name=$file]
    :if ([:len $fid] > 0) do={
        :local sz [/file get $fid size]
        :if ($sz >= $minsize) do={
            /import file-name=$file
            /file remove $file
            :log info ("dlc-github: 清單已更新（" . $sz . " bytes）")
        } do={
            :log warning ("dlc-github: 下載的檔案過小（" . $sz . " bytes），不 import，保留舊清單")
            /file remove $file
        }
    } do={
        :log warning ("dlc-github: fetch 失敗，保留舊清單（可改 check-certificate=yes 或更新 RouterOS）")
    }
}

# dynamic IP 條目一過期就從 address-list 消失，流量會退回直連；拉長緩衝。
/ip dns
set address-list-extra-time=1h

/system scheduler
add name=dlc-github start-time=03:15:00 interval=1d on-event=dlc-github \
    comment="自動更新 dlc github 清單"
