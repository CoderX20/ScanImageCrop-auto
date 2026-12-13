param([switch]$Download)
$ErrorActionPreference='Stop'
$root=Split-Path $PSScriptRoot
Set-Location $root
$env:DOTNET_CLI_HOME="$root\runtime\dotnet-home"
$env:DOTNET_CLI_TELEMETRY_OPTOUT='1'
$env:DOTNET_GENERATE_ASPNET_CERTIFICATE='false'
$env:NUGET_PACKAGES="$root\runtime\nuget"
New-Item -ItemType Directory -Force runtime | Out-Null
function Get-VerifiedArchive($name,$url,$hash,$folder) {
    $archive="runtime\$name"
    if(!(Test-Path $archive)){
        if(!$Download){throw "本地缺少 $archive，请准备运行时或显式指定 -Download"}
        curl.exe -fLsS --retry 2 $url -o "$archive.part"
        if($LASTEXITCODE -or (Get-FileHash "$archive.part").Hash -ne $hash){throw "下载校验失败 $name"}
        Rename-Item -LiteralPath "$archive.part" -NewName $name
    }
    if((Get-FileHash $archive).Hash -ne $hash){throw "校验失败 $name"}
    Expand-Archive $archive $folder -Force
}
if(!(Test-Path runtime/python/python.exe)){
    Get-VerifiedArchive python311.zip 'https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip' '009D6BF7E3B2DDCA3D784FA09F90FE54336D5B60F0E0F305C37F400BF83CFD3B' runtime/python
    @('python311.zip','.','Lib/site-packages','../../engine','import site') | Set-Content runtime/python/python311._pth -Encoding ascii
}
if(!(Test-Path runtime/python/Lib/site-packages/paddle)){
    $flags=if(!$Download){@('--no-index','--find-links=runtime/wheels')}else{@()}
    python -m pip install --disable-pip-version-check @flags --only-binary=:all: --python-version 3.11 --no-compile --no-deps --target runtime/python/Lib/site-packages -r engine/requirements.lock
    if($LASTEXITCODE){throw '嵌入式依赖安装失败'}
}
$release='https://github.com/ggml-org/llama.cpp/releases/download/b13171'
if(!(Test-Path runtime/llama/llama-server.exe)){
    $name='llama-b13171-bin-win-cuda-12.4-x64.zip'
    Get-VerifiedArchive $name "$release/$name" 'EEB76673D161F9711ECCC069628D922ED2E21447F9204908A8B51C48BF07207B' runtime/llama
}
if(!(Test-Path runtime/llama/cudart64_12.dll)){
    $name='cudart-llama-bin-win-cuda-12.4-x64.zip'
    Get-VerifiedArchive $name "$release/$name" '8C79A9B226DE4B3CACFD1F83D24F962D0773BE79F1E7B75C6AF4DED7E32AE1D6' runtime/llama
}
$flags=if(!$Download){@('--source',"$root\runtime\nuget")}else{@()}
dotnet restore ScanImageCrop.sln -r win-x64 -p:SelfContained=true -p:NuGetAudit=false @flags
if($LASTEXITCODE){throw '还原 .NET 运行时失败'}
