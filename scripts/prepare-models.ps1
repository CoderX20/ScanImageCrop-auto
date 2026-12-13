param([string]$Directory=(Join-Path (Split-Path $PSScriptRoot) 'models'))
$ErrorActionPreference='Stop'
$base=(Resolve-Path $Directory).Path
$files=@('Qwen3-VL-4B-Instruct-Q4_K_M.gguf','mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf')
foreach($name in 'PP-OCRv5_mobile_det','PP-LCNet_x1_0_textline_ori'){
    foreach($ext in 'json','pdiparams','yml'){$files+="$name/inference.$ext"}
}
$hashes=foreach($name in $files){
    $f=Get-Item -LiteralPath (Join-Path $base $name)
    [pscustomobject]@{file=$name;bytes=$f.Length;sha256=(Get-FileHash -LiteralPath $f.FullName).Hash}
}
@{version='2.1';llama='b13171';paddle='3.2.2';files=$hashes} | ConvertTo-Json -Depth 4 | Set-Content "$base\manifest.json" -Encoding utf8
