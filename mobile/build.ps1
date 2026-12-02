# Build the phone app into mobile\build\deskpet-todo.apk without Gradle.
# Needs: JDK 17+ (javac/keytool/apksigner), Android build-tools 34 and platform 33.
# Usage:  powershell -ExecutionPolicy Bypass -File mobile\build.ps1

param([string]$Py = "", [string]$Jdk = "", [string]$Sdk = "")

$ErrorActionPreference = 'Continue'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

# Optional local overrides, never committed: mobile/build.local.ps1 may set
# $Py / $Jdk / $Sdk for this machine.
$local = Join-Path $here 'build.local.ps1'
if (Test-Path $local) { . $local }

if (-not $Py)  { $Py = 'python' }
if (-not $Jdk) { $Jdk = $env:JAVA_HOME }
if (-not $Sdk) { $Sdk = $env:ANDROID_SDK_ROOT }

if (-not $Jdk) { throw "JDK not found: set JAVA_HOME or pass -Jdk" }
if (-not $Sdk) { throw "Android SDK not found: set ANDROID_SDK_ROOT or pass -Sdk" }

$jdk    = $Jdk
$sd     = $Sdk
$tools  = Join-Path $sd 'android-14'          # build-tools 34.0.0
$jar    = Join-Path $sd 'android-13\android.jar'  # platform 33

if (-not (Test-Path $jdk))   { throw "JDK not found: $jdk" }
if (-not (Test-Path $jar))   { throw "android.jar not found: $jar" }
if (-not (Test-Path $tools)) { throw "build-tools not found: $tools" }

$env:JAVA_HOME = $jdk
$env:PATH = "$jdk\bin;$tools;$env:PATH"

$build = Join-Path $here 'build'
$res   = Join-Path $here 'res'
$src   = Join-Path $here 'src'
$ks    = Join-Path $build 'debug.keystore'
$apk   = Join-Path $build 'deskpet-todo.apk'

if (Test-Path $build) { Remove-Item -Recurse -Force $build }
New-Item -ItemType Directory -Force -Path $build, (Join-Path $build 'classes'), (Join-Path $build 'dex') | Out-Null

Write-Host '== 1/7 icon =='
& $Py (Join-Path $here 'tools\make_icon.py')

Write-Host '== 2/7 resources =='
& (Join-Path $tools 'aapt2.exe') compile --dir $res -o (Join-Path $build 'res.zip')

Write-Host '== 3/7 link manifest =='
& (Join-Path $tools 'aapt2.exe') link `
    -o (Join-Path $build 'base.apk') `
    -I $jar `
    --manifest (Join-Path $here 'AndroidManifest.xml') `
    -R (Join-Path $build 'res.zip') `
    --auto-add-overlay `
    --min-sdk-version 24 --target-sdk-version 33 `
    --version-code 1 --version-name 1.0

Write-Host '== 4/7 javac =='
$sources = Get-ChildItem -Path $src -Recurse -Filter *.java | ForEach-Object { $_.FullName }
& (Join-Path $jdk 'bin\javac.exe') `
    -encoding UTF-8 -source 8 -target 8 -nowarn `
    -bootclasspath $jar -classpath $jar `
    -d (Join-Path $build 'classes') @sources
if ($LASTEXITCODE -ne 0) { throw "javac failed ($LASTEXITCODE)" }

Write-Host '== 5/7 d8 =='
# javac 11+ marks the synthetic outer-instance parameter of inner classes in a
# MethodParameters entry with a null name; d8 NPEs on that. Strip it first.
& $Py (Join-Path $here 'tools\strip_method_parameters.py') (Join-Path $build 'classes')
$classes = Get-ChildItem -Path (Join-Path $build 'classes') -Recurse -Filter *.class | ForEach-Object { $_.FullName }
& (Join-Path $tools 'd8.bat') --lib $jar --min-api 24 --output (Join-Path $build 'dex') @classes
if ($LASTEXITCODE -ne 0) { throw "d8 failed ($LASTEXITCODE)" }

Write-Host '== 6/7 package =='
$unsigned = Join-Path $build 'unsigned.apk'
Copy-Item (Join-Path $build 'base.apk') $unsigned
& $Py (Join-Path $here 'tools\add_dex.py') $unsigned (Join-Path $build 'dex\classes.dex')

& (Join-Path $tools 'zipalign.exe') -f 4 $unsigned (Join-Path $build 'aligned.apk')
if ($LASTEXITCODE -ne 0) { throw "zipalign failed ($LASTEXITCODE)" }

Write-Host '== 7/7 sign =='
if (-not (Test-Path $ks)) { & (Join-Path $jdk 'bin\keytool.exe') -genkeypair -v `
    -keystore $ks -storepass android -keypass android -alias androiddebugkey `
    -dname "CN=Android Debug,O=Android,C=US" -keyalg RSA -keysize 2048 -validity 10000 2>$null }
& (Join-Path $tools 'apksigner.bat') sign `
    --ks $ks --ks-pass pass:android --key-pass pass:android `
    --min-sdk-version 24 `
    --out $apk (Join-Path $build 'aligned.apk')
if ($LASTEXITCODE -ne 0) { throw "apksigner failed ($LASTEXITCODE)" }

& (Join-Path $tools 'apksigner.bat') verify --print-certs $apk | Select-Object -First 4
Write-Host "`nAPK: $apk  ($([math]::Round((Get-Item $apk).Length/1KB,0)) KB)"
