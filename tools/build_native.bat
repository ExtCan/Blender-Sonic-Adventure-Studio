@echo off
rem Builds the console play mode runs the game on, with Visual Studio's compiler.
rem   tools\build_native.bat [path to vcvars64.bat]
setlocal
set "VCVARS=%~1"
if "%VCVARS%"=="" set "VCVARS=C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars64.bat"
call "%VCVARS%" >nul || exit /b 1
cd /d "%~dp0..\sonic_adventure_studio\game\native"
if not exist "%TEMP%\sas_native" mkdir "%TEMP%\sas_native"
cl /nologo /O2 /MT /W3 /fp:strict /c sh4.c /Fo:"%TEMP%\sas_native\sh4.obj" || exit /b 1
cl /nologo /O2 /MT /W3 /c tiles.c sound.c output.c /Fo"%TEMP%\sas_native\\" || exit /b 1
link /nologo /DLL /NOIMPLIB /NOEXP /OUT:sas_sh4_win64.dll "%TEMP%\sas_native\sh4.obj" "%TEMP%\sas_native\tiles.obj" "%TEMP%\sas_native\sound.obj" "%TEMP%\sas_native\output.obj" ole32.lib
