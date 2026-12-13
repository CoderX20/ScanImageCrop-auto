param([switch]$CodeOnly)
$ErrorActionPreference='Stop'
$root=Split-Path $PSScriptRoot
Set-Location $root
$env:DOTNET_CLI_HOME="$root\runtime\dotnet-home"
$env:DOTNET_CLI_TELEMETRY_OPTOUT='1'
$env:NUGET_PACKAGES="$root\runtime\nuget"
$out="$root\dist\ScanImageCrop"
foreach($dir in 'engine','config','licenses','runtime','models'){
    New-Item -ItemType Directory -Force "$out\$dir" | Out-Null
}
foreach($part in 'CLI','Gui'){
    dotnet publish "src\ScanImageCrop.$part" -r win-x64 -c Release --self-contained true --no-restore -o $out -p:DebugType=None
    if($LASTEXITCODE){throw "publish $part"}
}
function Copy-ProjectTree($source,$dest) {
    robocopy $source $dest /E /XD __pycache__ /XF *.pyc /NJH /NJS /NFL /NDL /NP | Out-Null
    if($LASTEXITCODE -ge 8){throw "copy $source"}
}
Copy-ProjectTree "$root\engine\scanimagecrop" "$out\engine\scanimagecrop"
Copy-Item README.md "$out\README.md"
New-Item -ItemType Directory -Force "$out\docs" | Out-Null
foreach($name in 'crop_v2.txt','crop_v2_4b.txt','page_direction_trial.txt','page_v1.txt'){
    $old=Join-Path "$out\engine\scanimagecrop\prompts" $name
    if(Test-Path -LiteralPath $old){Remove-Item -LiteralPath $old}
}
Copy-Item docs\V2.1验收记录.md "$out\docs"
if(!(Test-Path "$out\config\settings.json")){
    '{"schema_version":4}' | Set-Content "$out\config\settings.json" -Encoding utf8
}
if(!$CodeOnly){
    Copy-ProjectTree "$root\runtime\python" "$out\runtime\python"
    New-Item -ItemType Directory -Force "$out\runtime\llama" | Out-Null
    Copy-Item runtime\llama\*.dll,runtime\llama\llama-server.exe,runtime\llama\LICENSE* "$out\runtime\llama"
    Copy-Item models\Qwen3-VL-4B-Instruct-Q4_K_M.gguf,models\mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf "$out\models"
    foreach($name in 'PP-OCRv5_mobile_det','PP-LCNet_x1_0_textline_ori'){Copy-ProjectTree "models\$name" "$out\models\$name"}
    Copy-Item runtime\python\LICENSE.txt "$out\licenses\Python.txt"
    if(Test-Path licenses){Copy-ProjectTree licenses "$out\licenses"}
    & "$PSScriptRoot\prepare-models.ps1" -Directory "$out\models"
}
Write-Host $out
exit 0
