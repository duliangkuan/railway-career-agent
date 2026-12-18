# 铁轨智荐 · 每日 24 小时五源增量抓取 + 过期失效职位自动清退 + 双端快照自动发布脚本
$ErrorActionPreference = "Stop"
Set-Location "D:\Dev\railway-career-agent"
$env:PYTHONPATH = "D:\Dev\railway-career-agent"

Write-Host "[1/3] Running 5-source live crawler sync & expired job purge..."
python -m crawler.sync_runner --trigger scheduled_24h --rczp-notices 22 --iguopin-pages 1 --ncss-limit 12 --tech-limit 8

Write-Host "[2/3] Syncing snapshot to GitHub & Vercel (rail.dufengyun.xyz)..."
git add data/jobs_snapshot.json qoder_functions/jobs_data.ts
$hasChanges = git status --porcelain data/jobs_snapshot.json qoder_functions/jobs_data.ts
if ($hasChanges) {
    git commit -m "chore(data): automated 24h 5-source sync and expired jobs purge"
    git push origin main
    vercel --prod --yes
}

Write-Host "[3/3] Syncing domestic Qoder Sites Edge Function (railway-career-ow2yx71jjei.qoder.zone)..."
$qoderCli = "C:\Users\23303\.qoder-cn\bin\qoderclicn\qoderclicn.exe"
if (Test-Path $qoderCli) {
    & $qoderCli -w "D:\Dev\railway-career-agent" --permission-mode bypass_permissions -p "不要修改代码。请对现有站点（siteId='01a2887d-6174-74ce-b547-359a4231a041'）先用 get_site(include=['secrets']) 确认已同步的 DEEPSEEK_API_KEY，使用 webDirectory='qoder_dist'、functionDirectory='qoder_functions'、secretNames=['DEEPSEEK_API_KEY']（若存在）执行 prepare_site 并 publish_site 直至 published: true。"
}
Write-Host "Done."
