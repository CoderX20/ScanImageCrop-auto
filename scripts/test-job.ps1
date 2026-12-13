param([string]$Package=(Join-Path (Split-Path $PSScriptRoot) 'dist\ScanImageCrop'))
$ErrorActionPreference='Stop'
$exe=(Resolve-Path "$Package\ScanImageCrop.exe").Path
$report=Join-Path $Package 'logs\gui-self-test.txt'
function Get-JobDescendants([int]$Parent,[array]$Processes) {
    foreach ($item in $Processes){
        if ($item.ParentProcessId -eq $Parent){
            $item
            Get-JobDescendants $item.ProcessId $Processes
        }
    }
}
$gui=Start-Process -FilePath $exe -ArgumentList '--job-test' -WindowStyle Hidden -PassThru
$deadline=(Get-Date).AddSeconds(75)
while (!$gui.HasExited -and (Get-Date) -lt $deadline) {
    if ((Test-Path $report) -and ((Get-Content -Raw $report) -like "RUNNING $($gui.Id) *")) {break}
    Start-Sleep -Milliseconds 300
}
if($gui.HasExited -or (Get-Date) -ge $deadline){throw "测试启动失败 $report"}
$children=@(Get-JobDescendants $gui.Id (Get-CimInstance Win32_Process))
$children | Format-Table ProcessId,ParentProcessId,Name
if($children.Name -notcontains 'llama-server.exe' -or $children.Name -notcontains 'python.exe'){throw '模型进程未启动'}
if ($gui.Path -ne $exe -or $gui.HasExited){throw '测试目标已变化'}
$gui.Kill()
$gui.WaitForExit()
Start-Sleep -Seconds 2
foreach($child in $children){
    if(Get-Process -Id $child.ProcessId -ErrorAction SilentlyContinue){throw "子进程未退出 $($child.Name)"}
}
Write-Host "Job Object 回收通过，共 $($children.Count) 个关联子进程。"
$probe=Start-Process -FilePath $exe -ArgumentList '--self-test' -WindowStyle Hidden -PassThru
if(!$probe.WaitForExit(35000) -or $probe.ExitCode -ne 0){throw '重启自检失败'}
& "$Package\runtime\python\python.exe" -X utf8 -c "import sys,sqlite3;db=sqlite3.connect(sys.argv[1]);r=db.execute('SELECT status FROM batch_task ORDER BY rowid DESC LIMIT 1').fetchone();print(r);assert r==('interrupted',)" "$Package\data\processing.db"
if($LASTEXITCODE){throw '批次未恢复'}
