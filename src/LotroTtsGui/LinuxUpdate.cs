using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Security.Cryptography;

namespace LotroTtsGui;

internal static class LinuxUpdate
{
    private const string Launcher = "LOTRO-TTS";

    // Linux permits replacing the running executable by rename. Keep the current
    // process alive to report failures and replace the launcher last.
    internal static void Install(string baseDir, string payloadDir)
    {
        string launcher = Path.Combine(payloadDir, Launcher);
        byte[] expected;
        using (var stream = File.OpenRead(launcher))
        {
            Span<byte> header = stackalloc byte[20];
            stream.ReadExactly(header);
            if (!header[..6].SequenceEqual("\u007fELF\u0002\u0001"u8) || header[18] != 62 || header[19] != 0)
                throw new InvalidDataException("This download does not contain a Linux x64 app.");
            stream.Position = 0;
            expected = SHA256.HashData(stream);
        }

        string backupDir = Path.Combine(baseDir, "_update_temp", "previous");
        var changes = new Stack<(string Target, string? Backup)>();
        try
        {
            var files = Directory.EnumerateFiles(payloadDir, "*", SearchOption.AllDirectories)
                .Select(file => Path.GetRelativePath(payloadDir, file))
                .OrderBy(relative => relative == Launcher);
            foreach (string relative in files)
            {
                string path = relative.Replace(Path.DirectorySeparatorChar, '/');
                if (path is not (Launcher or "README.md") &&
                    !path.StartsWith("scripts/", StringComparison.Ordinal) &&
                    !path.StartsWith("src/", StringComparison.Ordinal) &&
                    !path.StartsWith("data/", StringComparison.Ordinal)) continue;
                if (path.EndsWith(".db", StringComparison.Ordinal) || path.Contains(".db-", StringComparison.Ordinal))
                    continue;

                string source = Path.Combine(payloadDir, relative);
                string target = Path.Combine(baseDir, relative);
                if (File.Exists(target) && path is ("src/npc/npc_races_custom.json" or "data/pronunciation_custom.json"))
                    continue;
                if (OperatingSystem.IsLinux() && (path == Launcher || path.EndsWith(".sh", StringComparison.Ordinal)))
                    File.SetUnixFileMode(source, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute |
                        UnixFileMode.GroupRead | UnixFileMode.GroupExecute | UnixFileMode.OtherRead | UnixFileMode.OtherExecute);

                Directory.CreateDirectory(Path.GetDirectoryName(target)!);
                string? backup = null;
                if (File.Exists(target))
                {
                    backup = Path.Combine(backupDir, relative);
                    Directory.CreateDirectory(Path.GetDirectoryName(backup)!);
                    File.Replace(source, target, backup);
                }
                else
                {
                    File.Move(source, target);
                }
                changes.Push((target, backup));
            }

            using var installed = File.OpenRead(Path.Combine(baseDir, Launcher));
            if (!expected.AsSpan().SequenceEqual(SHA256.HashData(installed)))
                throw new IOException("Installed executable failed verification.");
        }
        catch (Exception failure)
        {
            var errors = new List<Exception> { failure };
            foreach (var (target, backup) in changes)
            {
                try
                {
                    if (backup == null) File.Delete(target);
                    else File.Move(backup, target, overwrite: true);
                }
                catch (Exception recoveryError) { errors.Add(recoveryError); }
            }
            if (errors.Count > 1)
                throw new AggregateException("Recovery incomplete. Check _update_temp/previous and update.log.", errors);
            throw;
        }
    }

    internal static void Restart(string baseDir)
    {
        try
        {
            using var app = Process.Start(new ProcessStartInfo(Path.Combine(baseDir, Launcher))
                { WorkingDirectory = baseDir, UseShellExecute = false })
                ?? throw new IOException("Could not restart LOTRO-TTS.");
            Directory.Delete(Path.Combine(baseDir, "_update_temp"), recursive: true);
        }
        catch (Exception ex)
        {
            try { File.AppendAllText(Path.Combine(baseDir, "update.log"), $"[{DateTimeOffset.Now:O}] {ex}{Environment.NewLine}"); }
            catch (Exception logError) { Debug.WriteLine(logError); }
        }
    }
}
