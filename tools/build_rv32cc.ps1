param(
    [string]$CCompilerRoot = "c:\Work\CCompiler",
    [string]$BuildDir = "c:\Work\CCompiler\build-release",
    [string]$DestDll = "c:\Work\iceFUN\debugger\bin\rv32cc.dll"
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path $CCompilerRoot)) {
    throw "CCompiler repository not found at $CCompilerRoot"
}

Write-Host "Configuring Release build in $BuildDir..."
cmake -S $CCompilerRoot -B $BuildDir -G Ninja -DCMAKE_BUILD_TYPE=Release
if ($LASTEXITCODE -ne 0) { throw "CMake configure failed" }

Write-Host "Building CCompiler Release targets..."
cmake --build $BuildDir
if ($LASTEXITCODE -ne 0) { throw "CMake build failed" }

Write-Host "Running CCompiler ctest suite..."
ctest --test-dir $BuildDir --output-on-failure
if ($LASTEXITCODE -ne 0) { throw "ctest failed" }

$builtDll = Join-Path $BuildDir "rv32cc.dll"
if (-not (Test-Path $builtDll)) {
    throw "Built DLL not found at $builtDll"
}

$objdump = Get-Command objdump -ErrorAction SilentlyContinue
if ($objdump) {
    $dllImports = & $objdump.Source -p $builtDll | Select-String "DLL Name:"
    foreach ($line in $dllImports) {
        if ($line -match "libstdc\+\+|libgcc|libwinpthread") {
            throw "Unexpected MinGW runtime DLL dependency in rv32cc.dll: $line"
        }
    }
    Write-Host "Verified zero MinGW runtime DLL imports."
}

$destDir = Split-Path -Parent $DestDll
New-Item -ItemType Directory -Force -Path $destDir | Out-Null
Copy-Item -Force $builtDll $DestDll

$sz = (Get-Item $DestDll).Length
Write-Host "Updated $DestDll ($sz bytes)."
