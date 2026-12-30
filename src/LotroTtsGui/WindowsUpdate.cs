using System;
using System.Diagnostics;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Threading.Tasks;

namespace LotroTtsGui;

internal static class WindowsUpdate
{
    internal static async Task StartAsync(string baseDir, string payloadDir, string tag)
    {
        string exe = Path.Combine(payloadDir, "LOTRO-TTS.exe");
        if (!File.Exists(exe))
            throw new InvalidDataException("This download does not contain the Windows app.");

        // Published ProductVersion includes the optional Git commit after '+'.
        string? version = FileVersionInfo.GetVersionInfo(exe).ProductVersion;
        if (string.IsNullOrWhiteSpace(version) ||
            !string.Equals(version.Split('+')[0], tag.TrimStart('v', 'V'), StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException($"Expected {tag}, found {version ?? "an unversioned app"}.");

        string digest;
        await using (var stream = File.OpenRead(exe))
            digest = Convert.ToHexString(await SHA256.HashDataAsync(stream));

        string ready = Path.Combine(baseDir, "_update_temp", "updater.ready");
        File.Delete(ready);
        const string scriptName = "apply_update.cmd";
        await File.WriteAllTextAsync(Path.Combine(baseDir, scriptName),
            Script.ReplaceLineEndings("\r\n") + "\r\n", new UTF8Encoding(false));

        // Pass paths via the environment so cmd never reparses them as command arguments.
        var start = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "cmd.exe"),
            "/d /v:off /c apply_update.cmd")
        {
            WorkingDirectory = baseDir,
            UseShellExecute = false
        };
        start.Environment["LOTRO_PID"] = Environment.ProcessId.ToString();
        start.Environment["LOTRO_BASE"] = baseDir;
        start.Environment["LOTRO_PAYLOAD"] = payloadDir;
        start.Environment["LOTRO_DIGEST"] = digest;
        start.Environment["LOTRO_VERSION"] = version;
        using var updater = Process.Start(start) ?? throw new IOException("Could not start the Windows updater.");

        // Do not close the app until the updater has opened its log and acquired our process handle.
        var timer = Stopwatch.StartNew();
        while (!File.Exists(ready))
        {
            if (updater.HasExited)
                throw new IOException($"Updater exited during startup (code {updater.ExitCode}). See update.log.");
            if (timer.Elapsed > TimeSpan.FromSeconds(15))
            {
                updater.Kill(entireProcessTree: true);
                throw new TimeoutException("Windows updater did not start. See update.log.");
            }
            await Task.Delay(100);
        }
    }

    private const string Script = """
        @echo off
        setlocal DisableDelayedExpansion
        chcp 65001 >nul
        title LOTRO-TTS Auto-Updater
        if not defined LOTRO_BASE exit /b 1
        if /i not "%CD%"=="%LOTRO_BASE%" exit /b 1
        if not defined LOTRO_PAYLOAD exit /b 1
        if not defined LOTRO_PID exit /b 1
        echo Updating LOTRO-TTS. See update.log for details.
        call :install >>"update.log" 2>&1
        if errorlevel 1 goto failed
        echo Restarting LOTRO-TTS...
        start "" ".\LOTRO-TTS.exe"
        if errorlevel 1 goto failed
        rd /s /q "_update_temp" >>"update.log" 2>&1
        del /q "apply_update.cmd" & exit 0

        :failed
        echo [%date% %time%] Update failed. Keeping the downloaded files.>>"update.log"
        echo Update failed. See update.log in the LOTRO-TTS folder.
        if exist "_update_temp\updater.ready" pause
        exit /b 1

        :install
        echo [%date% %time%] Waiting for LOTRO-TTS to close.
        set "PS=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
        set "COPYTOOL=%SystemRoot%\System32\robocopy.exe"
        if not exist "%COPYTOOL%" exit /b 1
        "%PS%" -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; $p=Get-Process -Id $env:LOTRO_PID; $null=$p.Handle; [IO.File]::WriteAllText((Join-Path $env:LOTRO_BASE '_update_temp\updater.ready'),'ready'); if (!$p.WaitForExit(30000)) { throw 'Timed out waiting for LOTRO-TTS to close.' }"
        if errorlevel 1 exit /b 1
        set "CHECK_EXE=%LOTRO_PAYLOAD%\LOTRO-TTS.exe"
        call :verify
        if errorlevel 1 exit /b 1

        if not exist "%LOTRO_PAYLOAD%\python\win64\" goto app
        echo Updating Python and preserving installed packages...
        "%COPYTOOL%" "%LOTRO_PAYLOAD%\python\win64" "python\win64" /E /IS /IT /XD site-packages Scripts share /R:5 /W:1 /NP /NFL /NDL
        if errorlevel 8 goto copyFailed
        "%PS%" -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; Get-ChildItem -LiteralPath 'python\win64' -Filter '*._pth' | ForEach-Object { $file=$_.FullName; [IO.File]::WriteAllText($file,[IO.File]::ReadAllText($file).Replace('#import site','import site')) }"
        if errorlevel 1 exit /b 1

        :app
        echo Updating application files...
        "%COPYTOOL%" "%LOTRO_PAYLOAD%" "." /E /IS /IT /XD python engine models cache logs .git scratch _update_temp /XF LOTRO-TTS.exe apply_update.cmd config.json lotro.db translation_cache.db *.db-wal *.db-shm *.db-journal npc_races_custom.json pronunciation_custom.json *.log /R:5 /W:1 /NP /NFL /NDL
        if errorlevel 8 goto copyFailed
        if not exist "config.json" if exist "%LOTRO_PAYLOAD%\config.json" copy /y "%LOTRO_PAYLOAD%\config.json" "config.json" || exit /b 1
        if not exist "data\pronunciation_custom.json" if exist "%LOTRO_PAYLOAD%\data\pronunciation_custom.json" copy /y "%LOTRO_PAYLOAD%\data\pronunciation_custom.json" "data\pronunciation_custom.json" || exit /b 1

        echo Updating executable...
        "%COPYTOOL%" "%LOTRO_PAYLOAD%" "." LOTRO-TTS.exe /IS /IT /R:5 /W:1 /NP
        if errorlevel 8 goto copyFailed
        set "CHECK_EXE=.\LOTRO-TTS.exe"
        call :verify
        if errorlevel 1 exit /b 1
        exit /b 0

        :copyFailed
        echo Robocopy failed with exit code %errorlevel%.
        exit /b 1

        :verify
        echo Checking "%CHECK_EXE%"
        "%PS%" -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; $app=Get-Item -LiteralPath $env:CHECK_EXE; $sha=[Security.Cryptography.SHA256]::Create(); $file=$app.OpenRead(); try { $hash=[BitConverter]::ToString($sha.ComputeHash($file)).Replace('-','') } finally { $file.Dispose(); $sha.Dispose() }; if ($app.VersionInfo.ProductVersion -ne $env:LOTRO_VERSION -or $hash -ne $env:LOTRO_DIGEST) { throw 'Executable failed verification.' }; Write-Output ('Verified LOTRO-TTS ' + $app.VersionInfo.ProductVersion)"
        exit /b %errorlevel%
        """;
}
