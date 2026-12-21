# 取引時間中の取り込み直し（平日 9:05〜翌 1:05、5分ごと。Windows のタスクスケジューラから）
#
# 朝 8:30 の1回だけだと、夕方には4時間足が17時間前のものになり、ボードが
# 「データが古すぎる」で除外になる（2026-09-28 に確認）。昼から夜の取引時間に
# 画面を使えるよう、ボードで使う銘柄だけ取り直す。
#
# - **5分ごと**：強制条件は「最後の足が3本ぶん以内」で、5分足なら15分。1時間ごとでは
#   1時間のほとんどが「古すぎ」で除外になった（2026-09-28 に確認）。条件は緩めず、取り直す間隔を詰める
# - 直近だけ取って継ぎ足す（--recent）。60日ぶんを毎回取り直さない
# - 取り直すのはダッシュボードの銘柄（円建て3本・非円建ての選択・その円換算）だけ。相関の材料は毎時0〜4分の回だけ
#   時間帯（東京・ロンドン・NY）の始まりで非円建ての選択がまだ無い時だけ、ページを作る回に残りの候補も取る
# - **15分ごと（毎時0・15・30・45分台の回）に公開ページを作り直して送る**（2026-10-01）。
#   携帯は PC ではなく GitHub Pages を見るので、PC が止まっていても家の外でも見られる。
#   GitHub Pages は1時間に10回ほどまでなので、5分ごとには送らない
# - 朝のボードの記録は触らない（朝の処理だけが残す）
# - **ロンドン・ニューヨークの始まりのボードを残す**（2026-10-02）。毎回 record_session_board.py を
#   呼ぶが、始まりから1時間のあいだ以外は何もしないで終わる。残したときだけ記録に書く
# - 結果は logs/refresh.log に1行ずつ残す
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
$log = Join-Path $root "logs\refresh.log"
New-Item -ItemType Directory -Force (Split-Path $log) | Out-Null
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$env:FX_MARKET_DATA_PROVIDER = "csv"
$env:FX_CSV_DATA_DIR = "./data/real"

Set-Location $root
$start = Get-Date
# **1回ずつしか動かさない**（2026-11-12）。PC が重いと1回が5分を超え（11/11 は 859秒、11/12 10:00 の回は
# ページ作りだけで8分）、タスクの時間切れで止まるのは起動役だけなので、次の回が重なって動いていた。
# 名前つきの Mutex は、持っているプロセスが終われば（落ちても）自動で外れる。朝の処理も同じ名前で待つ
$mutex = New-Object System.Threading.Mutex($false, "Global\fx-ai-system-refresh")
try { $got = $mutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $got = $true }
if (-not $got) {
    $line = "{0:yyyy-MM-dd HH:mm} 相場=見送り（前の回が実行中） 0秒" -f $start
    Add-Content -Path $log -Value $line -Encoding utf8
    exit 0
}
# 円建ての3本 ＋ 今日選んだ非円建ての3本 ＋ その円換算（scripts/dashboard_pairs.py）。読めなければ円建ての3本
$list = (& $py scripts/dashboard_pairs.py 2>$null | Select-Object -Last 1)
if (-not $list -or $LASTEXITCODE -ne 0) { $list = "USDJPY,GBPJPY,EURJPY" }
$pairs = & $py scripts/fetch_yahoo.py --pairs $list --out data/real --pause 0.6 --recent 2>&1
$pairsCode = $LASTEXITCODE
# **前の回がまだ動いていれば、この回は見送る**（2026-11-12）。Yahoo が遅いと1回が10分を超え、
# 次の回と重なって同じファイルを書き合っていた（fetch_yahoo.py の FetchLock）。見送りは失敗ではないが、
# 健康診断は見送りの行を数えないので、続けば「最後の回が N 分前」で知らせる
if ($pairsCode -eq 3) {
    $line = "{0:yyyy-MM-dd HH:mm} 相場=見送り（前の回が実行中） {1}秒" -f $start, [int]((Get-Date) - $start).TotalSeconds
    Add-Content -Path $log -Value $line -Encoding utf8
    $mutex.ReleaseMutex()
    exit 0
}
$driversCode = "-"
if ($start.Minute -lt 5) {
    $drivers = & $py scripts/fetch_drivers.py 2>&1
    $driversCode = $LASTEXITCODE
}
$session = & $py scripts/record_session_board.py 2>&1
$sessionCode = $LASTEXITCODE
# **今日のブリーフがまだなら取り込む**（2026-12-21）。定期タスク（8:34・8:50）はファイルを書く許可を
# 待ったまま止まることが多かった（12/09〜12/18 の10回中8回）。タスクはダッシュボードを読むだけにし、
# その記録に残った読み取り結果を、ここで機械的に取り込む。取り込み済みならすぐ終わる
$brief = & $py scripts/import_brief.py --scan-recent --if-missing 2>&1
$briefCode = $LASTEXITCODE
$briefNew = ($briefCode -eq 0 -and -not ($brief -match '取り込み済み'))
$pageCode = "-"
$extraCode = "-"
if ($start.Minute % 15 -lt 5) {
    # 時間帯の始まり（非円建ての選択がまだ無い）だけ、残りの候補も取り込む。**ページを作る回だけ**
    # （選ぶのはページ作りなので、それ以外の回に取り込んでも使わない。Yahoo の制限を避ける）
    $extra = (& $py scripts/dashboard_pairs.py --extra 2>$null | Select-Object -Last 1)
    if ($extra) {
        $extraOut = & $py scripts/fetch_yahoo.py --pairs $extra --out data/real --pause 0.6 --recent --wait 60 2>&1
        $extraCode = $LASTEXITCODE
    }
    $page = & $py scripts/publish_board_page.py 2>&1
    $pageCode = $LASTEXITCODE
}
$secs = [int]((Get-Date) - $start).TotalSeconds

$line = "{0:yyyy-MM-dd HH:mm} 相場={1} 相関={2} ページ={3} {4}秒" -f $start, $pairsCode, $driversCode, $pageCode, $secs
if ($extraCode -ne "-") { $line += " 候補=$extraCode" }
if ($briefNew) { $line += " ブリーフ=取り込み" }
elseif ($briefCode -ne 0 -and $briefCode -ne 2) { $line += " ブリーフ=失敗($briefCode)" }
if ($pairsCode -ne 0) {
    # 書き込めなかったファイルの行（「×」）があれば、それを優先して残す
    $why = @($pairs | Where-Object { "$_" -match '^\s*×|書き込めなかった' } | Select-Object -Last 3)
    if (-not $why) { $why = @($pairs | Select-Object -Last 3) }
    $line += " | " + ($why -join " / ")
}
$sessionText = ($session | Where-Object { $_ -match '残しました|待ちます|作れません' }) -join " / "
if ($sessionCode -ne 0) { $line += " | 時間帯のボード: 終了コード=$sessionCode " + (($session | Select-Object -Last 2) -join " / ") }
elseif ($sessionText) { $line += " | 時間帯のボード: " + $sessionText }
if ($pageCode -ne "-" -and $pageCode -ne 0) { $line += " | ページ: " + (($page | Select-Object -Last 2) -join " / ") }
# **API が固まっていたら立ち上げ直す**（2026-11-13）。11/13 朝、API が CPU 0・応答なしのまま固まり、
# 画面が「API に繋がりません」になった。PC が重い時の一時的な遅さで立ち上げ直さないよう、
# 45秒待っても答えない回が**2回続いたら**立ち上げ直す（1回目は印のファイルを置くだけ）
$apiMark = Join-Path $root "logs\api_unresponsive.mark"
$apiOk = $false
try { $apiOk = ((Invoke-WebRequest "http://127.0.0.1:8000/health" -UseBasicParsing -TimeoutSec 45).StatusCode -eq 200) } catch { }
if ($apiOk) {
    Remove-Item $apiMark -ErrorAction SilentlyContinue
} elseif (-not (Test-Path $apiMark)) {
    Set-Content -Path $apiMark -Value ("{0:yyyy-MM-dd HH:mm}" -f (Get-Date)) -Encoding utf8
    $line += " | API: 応答なし（次の回も答えなければ立ち上げ直します）"
} else {
    Remove-Item $apiMark -ErrorAction SilentlyContinue
    foreach ($c in @(Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue)) {
        try { Stop-Process -Id $c.OwningProcess -Force -ErrorAction Stop } catch { }
    }
    Start-Sleep -Seconds 2
    $env:FX_ENV = "development"
    Start-Process -FilePath $py -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000", "--log-level", "warning" `
        -WorkingDirectory (Join-Path $root "backend") -WindowStyle Hidden
    $line += " | API: 2回続けて応答なし → 立ち上げ直しました"
}
Add-Content -Path $log -Value $line -Encoding utf8
$mutex.ReleaseMutex()
