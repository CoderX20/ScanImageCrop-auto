param([switch]$SkipGpu)
$ErrorActionPreference='Stop'
Set-Location (Split-Path $PSScriptRoot)
$python='.\runtime\python\python.exe'
$cli='.\dist\ScanImageCrop\ScanImageCrop.CLI.exe'
& $python -X utf8 -m unittest discover -s tests
if($LASTEXITCODE){throw '单元测试失败'}
& $python -X utf8 tests/live_single.py
if($LASTEXITCODE){throw '文字行四向验证失败'}
& $python -X utf8 tests/worker_live.py
if($LASTEXITCODE){throw 'Worker 协议验证失败'}
if($SkipGpu){$result=& $cli doctor --part ocr}
else{$result=& $cli doctor}
if($LASTEXITCODE){throw "$result"}
$data=$result|ConvertFrom-Json
if($data.status -ne 'ready' -or (!$SkipGpu -and !$data.checks.combined.output_committed)){throw "$result"}
Write-Host "V2.1 doctor OK"
if(!$SkipGpu){
    & $python -X utf8 tests/worker_live.py --gpu
    if($LASTEXITCODE){throw '推理中取消或后续页面恢复失败'}
}
