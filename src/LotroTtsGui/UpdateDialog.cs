using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net.Http;
using System.Threading.Tasks;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.ApplicationLifetimes;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;

namespace LotroTtsGui
{
    public class UpdateDialog : Window
    {
        private readonly UpdateInfo updateInfo;
        private readonly string baseDir;
        private readonly IBrush bgDark = new SolidColorBrush(Color.FromRgb(20, 22, 28));
        private readonly IBrush bgCard = new SolidColorBrush(Color.FromRgb(30, 34, 43));
        private readonly IBrush bgLog = new SolidColorBrush(Color.FromRgb(14, 16, 20));
        private readonly IBrush borderBrush = new SolidColorBrush(Color.FromRgb(55, 60, 72));
        private readonly IBrush goldAccent = new SolidColorBrush(Color.FromRgb(212, 175, 55));
        private readonly IBrush textLight = new SolidColorBrush(Color.FromRgb(232, 234, 237));
        private readonly IBrush textMuted = new SolidColorBrush(Color.FromRgb(154, 160, 166));
        private readonly IBrush greenOk = new SolidColorBrush(Color.FromRgb(46, 160, 67));
        private readonly IBrush amberWarn = new SolidColorBrush(Color.FromRgb(210, 153, 34));
        private readonly IBrush redStop = new SolidColorBrush(Color.FromRgb(196, 43, 28));

        private Button btnAutoUpdate = null!;
        private Button btnOpenBrowser = null!;
        private Button btnClose = null!;
        private StackPanel pnlProgress = null!;
        private ProgressBar progressBar = null!;
        private TextBlock lblProgressStatus = null!;

        public UpdateDialog(UpdateInfo info, string baseDir)
        {
            this.updateInfo = info;
            this.baseDir = baseDir;

            Title = $"LOTRO-TTS Update — {info.TagName}";
            Width = 640;
            Height = 520;
            MinWidth = 520;
            MinHeight = 400;
            WindowStartupLocation = WindowStartupLocation.CenterOwner;
            Background = bgDark;

            try
            {
                using var iconStream = Avalonia.Platform.AssetLoader.Open(new Uri("avares://LOTRO-TTS/lotro_tts.ico"));
                Icon = new WindowIcon(iconStream);
            }
            catch { }

            InitializeUi();
        }

        private void InitializeUi()
        {
            var mainGrid = new Grid
            {
                Margin = new Thickness(20),
                RowDefinitions = new RowDefinitions("Auto,Auto,*,Auto,Auto")
            };

            // 0. Title & Release Name
            var headerStack = new StackPanel { Margin = new Thickness(0, 0, 0, 12) };
            var lblTitle = new TextBlock
            {
                Text = updateInfo.IsPrerelease ? "New Pre-Release Available! (Beta)" : "New Update Available!",
                FontSize = 18,
                FontWeight = FontWeight.Bold,
                Foreground = updateInfo.IsPrerelease ? amberWarn : goldAccent
            };
            var releaseStack = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                Spacing = 8,
                Margin = new Thickness(0, 4, 0, 0)
            };
            var lblRelease = new TextBlock
            {
                Text = $"{updateInfo.TagName}: {updateInfo.ReleaseName}",
                FontSize = 14,
                FontWeight = FontWeight.SemiBold,
                Foreground = textLight,
                VerticalAlignment = VerticalAlignment.Center
            };
            releaseStack.Children.Add(lblRelease);

            if (updateInfo.IsPrerelease)
            {
                var badge = new Border
                {
                    Background = amberWarn,
                    CornerRadius = new CornerRadius(3),
                    Padding = new Thickness(6, 2),
                    VerticalAlignment = VerticalAlignment.Center
                };
                var lblBadge = new TextBlock
                {
                    Text = "PRE-RELEASE / BETA",
                    FontSize = 10,
                    FontWeight = FontWeight.Bold,
                    Foreground = Brushes.Black
                };
                badge.Child = lblBadge;
                releaseStack.Children.Add(badge);
            }

            headerStack.Children.Add(lblTitle);
            headerStack.Children.Add(releaseStack);
            Grid.SetRow(headerStack, 0);
            mainGrid.Children.Add(headerStack);

            // 1. Release Info
            var lblSub = new TextBlock
            {
                Text = "Changelog and Release Notes:",
                FontSize = 12,
                Foreground = textMuted,
                Margin = new Thickness(0, 0, 0, 6)
            };
            Grid.SetRow(lblSub, 1);
            mainGrid.Children.Add(lblSub);

            // 2. Scrollable Body
            var notesBorder = new Border
            {
                Background = bgLog,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(4),
                Padding = new Thickness(10)
            };
            var scroll = new ScrollViewer();
            var txtBody = new TextBlock
            {
                Text = string.IsNullOrWhiteSpace(updateInfo.Body) ? "No changelog provided." : updateInfo.Body,
                Foreground = textLight,
                FontSize = 12,
                FontFamily = FontFamily.Parse("Consolas, monospace"),
                TextWrapping = TextWrapping.Wrap
            };
            scroll.Content = txtBody;
            notesBorder.Child = scroll;
            Grid.SetRow(notesBorder, 2);
            mainGrid.Children.Add(notesBorder);

            // 3. Progress Row (hidden by default)
            pnlProgress = new StackPanel
            {
                Margin = new Thickness(0, 10, 0, 0),
                IsVisible = false
            };
            lblProgressStatus = new TextBlock
            {
                Text = "Downloading update",
                FontSize = 12,
                TextWrapping = TextWrapping.Wrap,
                Foreground = textLight,
                Margin = new Thickness(0, 0, 0, 4)
            };
            progressBar = new ProgressBar
            {
                Height = 12,
                Minimum = 0,
                Maximum = 100,
                Value = 0,
                Foreground = goldAccent,
                Background = bgCard
            };
            pnlProgress.Children.Add(lblProgressStatus);
            pnlProgress.Children.Add(progressBar);
            Grid.SetRow(pnlProgress, 3);
            mainGrid.Children.Add(pnlProgress);

            // 4. Actions Row
            var buttonPanel = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                HorizontalAlignment = HorizontalAlignment.Right,
                Spacing = 10,
                Margin = new Thickness(0, 16, 0, 0)
            };

            btnAutoUpdate = new Button
            {
                Content = "Download & Install Update",
                Background = goldAccent,
                Foreground = new SolidColorBrush(Color.FromRgb(20, 22, 28)),
                FontWeight = FontWeight.Bold,
                Padding = new Thickness(16, 6),
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            btnAutoUpdate.Click += async (s, e) => await StartAutoUpdateAsync();

            btnOpenBrowser = new Button
            {
                Content = "Open in Browser",
                Background = bgCard,
                Foreground = textLight,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                Padding = new Thickness(14, 6),
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            btnOpenBrowser.Click += (s, e) =>
            {
                try
                {
                    string target = !string.IsNullOrEmpty(updateInfo.HtmlUrl)
                        ? updateInfo.HtmlUrl
                        : "https://github.com/ElianMoirtide/LOTRO-TTS/releases";
                    Process.Start(new ProcessStartInfo(target) { UseShellExecute = true });
                }
                catch { }
            };

            btnClose = new Button
            {
                Content = "Close",
                Background = bgCard,
                Foreground = textLight,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                Padding = new Thickness(14, 6),
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            btnClose.Click += (s, e) => Close();
            Closing += (_, e) => { if (!btnClose.IsEnabled) e.Cancel = true; };

            buttonPanel.Children.Add(btnAutoUpdate);
            buttonPanel.Children.Add(btnOpenBrowser);
            buttonPanel.Children.Add(btnClose);
            Grid.SetRow(buttonPanel, 4);
            mainGrid.Children.Add(buttonPanel);

            if (string.IsNullOrEmpty(updateInfo.DownloadUrl))
            {
                btnAutoUpdate.IsEnabled = false;
                lblProgressStatus.Text = "The package for your system is not ready yet. Close this window and click the update button again in a few minutes.";
                lblProgressStatus.Foreground = amberWarn;
                progressBar.IsVisible = false;
                pnlProgress.IsVisible = true;
            }
            Content = mainGrid;
        }

        private async Task StartAutoUpdateAsync()
        {
            if (string.IsNullOrEmpty(updateInfo.DownloadUrl)) return;

            btnAutoUpdate.IsEnabled = false;
            btnOpenBrowser.IsEnabled = false;
            btnClose.IsEnabled = false;
            pnlProgress.IsVisible = true;
            lblProgressStatus.Foreground = textLight;
            lblProgressStatus.Text = "Starting download";
            progressBar.Value = 0;

            string tempDir = Path.Combine(baseDir, "_update_temp");
            string downloadFile = Path.Combine(tempDir, Path.GetFileName(updateInfo.DownloadFileName));
            string extractDir = Path.Combine(tempDir, "extracted");

            try
            {
                File.AppendAllText(Path.Combine(baseDir, "update.log"),
                    $"[{DateTimeOffset.Now:O}] Downloading {updateInfo.TagName}{Environment.NewLine}");
                string previous = Path.Combine(tempDir, "previous");
                if (Directory.Exists(previous) && Directory.EnumerateFiles(previous, "*", SearchOption.AllDirectories).Any())
                    throw new IOException("Previous recovery files found. Check _update_temp/previous and update.log.");
                if (Directory.Exists(tempDir))
                    Directory.Delete(tempDir, true);
                Directory.CreateDirectory(tempDir);

                // Download with progress
                using var client = new HttpClient();
                client.DefaultRequestHeaders.Add("User-Agent", "LOTRO-TTS-AutoUpdater");
                client.Timeout = TimeSpan.FromMinutes(5);

                using var response = await client.GetAsync(updateInfo.DownloadUrl, HttpCompletionOption.ResponseHeadersRead);
                response.EnsureSuccessStatusCode();

                long? totalBytes = response.Content.Headers.ContentLength;
                using var contentStream = await response.Content.ReadAsStreamAsync();
                using var fileStream = new FileStream(downloadFile, FileMode.Create, FileAccess.Write, FileShare.None, 8192, true);

                byte[] buffer = new byte[16384];
                long totalRead = 0;
                int read;

                while ((read = await contentStream.ReadAsync(buffer, 0, buffer.Length)) > 0)
                {
                    await fileStream.WriteAsync(buffer, 0, read);
                    totalRead += read;

                    if (totalBytes.HasValue && totalBytes.Value > 0)
                    {
                        double percent = (double)totalRead / totalBytes.Value * 100.0;
                        progressBar.Value = percent * .9;
                        long mbRead = totalRead / (1024 * 1024);
                        long mbTotal = totalBytes.Value / (1024 * 1024);
                        lblProgressStatus.Text = $"Downloading update: {mbRead} MB / {mbTotal} MB ({percent:F0}%)";
                    }
                    else
                    {
                        long mbRead = totalRead / (1024 * 1024);
                        lblProgressStatus.Text = $"Downloading update: {mbRead} MB...";
                    }
                }
                fileStream.Close();

                lblProgressStatus.Text = "Unpacking update";
                progressBar.Value = 95;

                string payloadDir = extractDir;
                if (updateInfo.IsDirectExe)
                {
                    Directory.CreateDirectory(extractDir);
                    string targetExeName = OperatingSystem.IsWindows() ? "LOTRO-TTS.exe" : "LOTRO-TTS";
                    string targetExe = Path.Combine(extractDir, targetExeName);
                    File.Copy(downloadFile, targetExe, true);
                }
                else
                {
                    ZipFile.ExtractToDirectory(downloadFile, extractDir);

                    // Also accept packages wrapped in a single directory.
                    string[] subDirs = Directory.GetDirectories(extractDir);
                    string[] directFiles = Directory.GetFiles(extractDir);
                    if (directFiles.Length == 0 && subDirs.Length == 1)
                    {
                        payloadDir = subDirs[0];
                    }
                }

                lblProgressStatus.Text = "Checking and installing the update";
                if (Application.Current?.ApplicationLifetime is not IClassicDesktopStyleApplicationLifetime desktop)
                    throw new InvalidOperationException("The app cannot shut down safely.");
                if (OperatingSystem.IsWindows())
                {
                    await WindowsUpdate.StartAsync(baseDir, payloadDir, updateInfo.TagName);
                }
                else
                {
                    await Task.Run(() => LinuxUpdate.Install(baseDir, payloadDir));
                    desktop.Exit += (_, _) => LinuxUpdate.Restart(baseDir);
                }
                btnClose.IsEnabled = true;
                desktop.Shutdown();
            }
            catch (Exception ex)
            {
                try { File.AppendAllText(Path.Combine(baseDir, "update.log"), $"[{DateTimeOffset.Now:O}] {ex}{Environment.NewLine}"); }
                catch (Exception logError) { Debug.WriteLine(logError); }
                lblProgressStatus.Text = $"Update failed: {ex.Message}";
                lblProgressStatus.Foreground = redStop;
                btnAutoUpdate.IsEnabled = true;
                btnOpenBrowser.IsEnabled = true;
                btnClose.IsEnabled = true;
            }
        }
    }
}
