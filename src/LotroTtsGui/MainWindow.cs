using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Formats.Tar;
using System.IO;
using System.IO.Compression;
using System.Net.Http;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Documents;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;

namespace LotroTtsGui
{
    public class MainWindow : Window
    {
        private const int RequiredQuestSchema = 4;
        public const string AppVersion = "v2.0";

        private readonly string baseDir;
        private string pythonExe;
        private readonly string configPath;
        private string stopHotkey = "pause";
        private string replayHotkey = "scroll_lock";
        private string skipHotkey = "end";
        private double savedNormalWidth = 960;
        private double savedNormalHeight = 720;
        private bool savedIsMaximized = false;
        private bool isLoadingConfig = false;

        // Status controls
        private TextBlock lblEnvStatus = null!;
        private TextBlock lblDbStatus = null!;
        private TextBlock lblPluginStatus = null!;

        // Config controls
        private ComboBox cmbClientLang = null!;
        private ComboBox cmbTtsLang = null!;
        private ComboBox cmbComputeMode = null!;
        private ComboBox cmbTtsEngine = null!;
        private StackPanel pnlQwenModel = null!;
        private ComboBox cmbQwenModel = null!;
        private Slider sliderVolume = null!;
        private TextBlock lblVolumeTitle = null!;
        private volatile int currentVolume = 80;
        private CancellationTokenSource? volumeDebounceCts;
        private Slider sliderSpeed = null!;
        private TextBlock lblSpeedTitle = null!;
        private volatile int currentSpeed = 100;
        private int paragraphPauseMs = 550;
        private CancellationTokenSource? speedDebounceCts;
        private CheckBox chkQueueMode = null!;
        private CheckBox chkAudioDucking = null!;
        private Slider sliderDuckVolume = null!;
        private TextBlock lblDuckTitle = null!;
        private volatile bool audioDuckingEnabled = true;
        private volatile int currentDuckVolume = 35;
        private CancellationTokenSource? duckDebounceCts;
        private CancellationTokenSource? unduckDelayCts;
        private readonly object duckStateLock = new();
        private readonly object stdinLock = new();
        private CheckBox chkMiddleMouse = null!;
        private CheckBox chkNarratorMode = null!;
        private ComboBox cmbNarratorVoice = null!;
        private string savedNarratorVoice = "man_male_1";
        private CheckBox chkOverlayEnabled = null!;
        private ComboBox cmbOverlayLayout = null!;
        private Button btnOverlaySettings = null!;
        private CheckBox chkIdlePreGen = null!;
        private TextBlock lblZonePreGenStatus = null!;
        private bool idlePreGenEnabled = false;
        private OverlayConfig overlayConfig = new();
        private OverlayWindow? overlayWindow = null;
        private int? currentZoneCategoryId = null;
        private string currentZoneName = "";
        private PreGenPlayerProfile? detectedPlayerProfile = null;
        private TextBox txtPlayerName = null!;
        private ComboBox cmbPlayerRace = null!;
        private ComboBox cmbPlayerGender = null!;
        private ComboBox cmbPlayerClass = null!;
        private CancellationTokenSource? playerSaveDebounceCts;
        private Button btnStartStop = null!;
        private Button btnReplayLast = null!;
        private Button btnSkipNext = null!;

        // Tool buttons
        private Button btnSetupAi = null!;
        private Button btnRebuildDb = null!;
        private Button btnUpdateSources = null!;
        private Button btnInstallPlugin = null!;
        private Button btnTestSpeech = null!;
        private Button btnPreGenZone = null!;

        // Update Checker
        private Button btnUpdateBadge = null!;
        private CheckBox chkIncludePrereleases = null!;
        private bool includePrereleases = false;
        private bool dismissedQwen3Notice = false;
        private UpdateInfo? latestUpdateInfo = null;
        private bool isCheckingUpdates = false;

        // Report & DB metadata state
        private sealed class DatabaseStatusInfo
        {
            public bool Exists { get; set; }
            public bool Ready { get; set; }
            public string Status { get; set; } = "missing";
            public bool NeedsRebuild { get; set; }
            public bool UpdateRecommended { get; set; }
            public int SizeMb { get; set; }
            public int? SchemaVersion { get; set; }
            public int RequiredSchemaVersion { get; set; } = RequiredQuestSchema;
            public string BuiltAppVersion { get; set; } = "";
            public string BuiltAtUtc { get; set; } = "";
            public string Reason { get; set; } = "";
        }

        private DatabaseStatusInfo? latestDbStatus = null;
        private List<string> remoteDataUpdates = new();
        private int dataRevision;
        private const string UpdateDataArgs = "-u \"scripts/update_sources.py\" --generate-db --app-version \"" + AppVersion + "\"";
        private string currentScanId = "";
        private bool previewReady;
        private VoiceReportContext? lastVoiceReportContext = null;
        private string savedReportEndpoint = "";

        // Log Console
        private ScrollViewer logScrollViewer = null!;
        private SelectableTextBlock logTextBlock = null!;
        private Button btnReportIssue = null!;
        private TextBlock lblLastVoiceHint = null!;
        private readonly List<string> recentLogLines = new();
        private readonly object logHistoryLock = new();

        // Process state
        private Process? activeProcess = null;
        private bool isServiceRunning = false;
        private bool isTaskRunning = false;

        // Theme brushes
        private readonly IBrush bgDark = new SolidColorBrush(Color.FromRgb(20, 22, 28));
        private readonly IBrush bgCard = new SolidColorBrush(Color.FromRgb(30, 34, 43));
        private readonly IBrush bgLog = new SolidColorBrush(Color.FromRgb(14, 16, 20));
        private readonly IBrush borderBrush = new SolidColorBrush(Color.FromRgb(55, 60, 72));
        private readonly IBrush goldAccent = new SolidColorBrush(Color.FromRgb(212, 175, 55));
        private readonly IBrush textLight = new SolidColorBrush(Color.FromRgb(232, 234, 237));
        private readonly IBrush textMuted = new SolidColorBrush(Color.FromRgb(154, 160, 166));
        private readonly IBrush greenOk = new SolidColorBrush(Color.FromRgb(46, 160, 67));
        private readonly IBrush redStop = new SolidColorBrush(Color.FromRgb(196, 43, 28));
        private readonly IBrush amberWarn = new SolidColorBrush(Color.FromRgb(210, 153, 34));

        public MainWindow()
        {
            baseDir = AppContext.BaseDirectory.TrimEnd('\\', '/');
            pythonExe = LotroPathDetector.GetPythonExecutable(baseDir);
            configPath = Path.Combine(baseDir, "config.json");

            Title = "LOTRO-TTS";
            Width = 960;
            Height = 720;
            MinWidth = 880;
            MinHeight = 620;
            Background = bgDark;
            WindowStartupLocation = WindowStartupLocation.CenterScreen;
            try
            {
                using var iconStream = Avalonia.Platform.AssetLoader.Open(new Uri("avares://LOTRO-TTS/lotro_tts.ico"));
                Icon = new WindowIcon(iconStream);
            }
            catch { }

            LoadSavedWindowSize();
            Width = savedNormalWidth;
            Height = savedNormalHeight;
            if (savedIsMaximized)
            {
                WindowState = WindowState.Maximized;
            }

            isLoadingConfig = true;
            try
            {
                InitializeUi();
                PopulateNarratorVoices();
                LoadConfig();
                RefreshSystemStatus(checkDbAsync: false);
            }
            finally
            {
                isLoadingConfig = false;
            }

            this.PropertyChanged += (s, e) =>
            {
                if (isLoadingConfig) return;
                if (e.Property.Name == nameof(WindowState))
                {
                    savedIsMaximized = (WindowState == WindowState.Maximized);
                }
                else if (e.Property.Name == nameof(Bounds) || e.Property.Name == nameof(ClientSize))
                {
                    if (WindowState == WindowState.Normal)
                    {
                        if (Bounds.Width >= MinWidth) savedNormalWidth = Bounds.Width;
                        if (Bounds.Height >= MinHeight) savedNormalHeight = Bounds.Height;
                    }
                }
            };

            this.Closing += (s, e) =>
            {
                try { volumeDebounceCts?.Cancel(); } catch (ObjectDisposedException) { }
                try { speedDebounceCts?.Cancel(); } catch (ObjectDisposedException) { }
                try { duckDebounceCts?.Cancel(); } catch (ObjectDisposedException) { }
                try { playerSaveDebounceCts?.Cancel(); } catch (ObjectDisposedException) { }
                SaveConfig();
                try { overlayWindow?.ForceClose(); } catch { }
                StopActiveProcess();
                RestoreAudioDuckImmediate();
            };

            AppendLog("======================================================================", goldAccent);
            AppendLog($"  LOTRO-TTS {AppVersion} — Local Voiceover System for Middle-earth", goldAccent);
            AppendLog("======================================================================", goldAccent);
            AppendLog("Ready. Click 'START LOTRO-TTS' to launch.", textLight);

            string dbFile = Path.Combine(baseDir, "data", "lotro.db");
            int revision = dataRevision;
            _ = Task.Run(() =>
            {
                var dbStatus = QueryDatabaseStatus(dbFile);
                bool pluginOutdated = IsPluginUpdateAvailable();
                Dispatcher.UIThread.Post(() =>
                {
                    if (revision == dataRevision)
                        ApplyDatabaseStatusToUi(dbStatus, logNotice: true);
                    if (pluginOutdated)
                        AppendLog("[NOTICE] Updated LOTRO Lua Plugin detected. Click 'Install LOTRO Plugin' to update your in-game plugin.", amberWarn);
                });
            });

            // Background update checks & one-time Qwen3 engine notice after UI is loaded
            this.Loaded += async (s, e) =>
            {
                if (!dismissedQwen3Notice)
                {
                    await Task.Delay(350);
                    await ShowQwen3NoticeDialogAsync();
                }
                await Task.Delay(700);
                var appCheck = RunUpdateCheckAsync(silent: true);
                var dataCheck = RunRemoteDataCheckAsync(silent: true);
                await Task.WhenAll(appCheck, dataCheck);
            };
        }

        private void InitializeUi()
        {
            var rootGrid = new Grid
            {
                Margin = new Thickness(16, 12, 16, 16),
                RowDefinitions = new RowDefinitions("Auto,Auto,Auto,Auto,*,Auto")
            };

            // 0. Header (Title, Version, Update Badge)
            var headerGrid = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"),
                Margin = new Thickness(0, 0, 0, 10)
            };

            // Keep title and version in a single TextBlock so they always share the exact same typographic baseline
            // regardless of taller controls (e.g. CheckBox/Button) or DPI scaling in headerGrid.
            var titleInlines = new InlineCollection();
            titleInlines.Add(new Run
            {
                Text = "LOTRO-TTS",
                FontSize = 20,
                FontWeight = FontWeight.Bold,
                Foreground = goldAccent
            });
            titleInlines.Add(new Run
            {
                Text = $"  {AppVersion}",
                FontSize = 11,
                FontWeight = FontWeight.Normal,
                Foreground = textMuted
            });
            var lblTitle = new TextBlock
            {
                VerticalAlignment = VerticalAlignment.Center,
                Inlines = titleInlines
            };
            Grid.SetColumn(lblTitle, 0);
            headerGrid.Children.Add(lblTitle);

            var updateControls = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                VerticalAlignment = VerticalAlignment.Center,
                Spacing = 10
            };

            chkIncludePrereleases = new CheckBox
            {
                Content = "Include Pre-Releases (Beta)",
                IsChecked = includePrereleases,
                Foreground = textMuted,
                FontSize = 11.5,
                VerticalAlignment = VerticalAlignment.Center
            };
            chkIncludePrereleases.IsCheckedChanged += (s, e) =>
            {
                includePrereleases = chkIncludePrereleases.IsChecked ?? false;
                SaveConfig();
                _ = RunUpdateCheckAsync(silent: true);
            };

            btnUpdateBadge = new Button
            {
                Content = "Check for Updates",
                FontSize = 12,
                Foreground = textMuted,
                Background = bgCard,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                Padding = new Thickness(10, 4),
                Cursor = new Cursor(StandardCursorType.Hand),
                VerticalAlignment = VerticalAlignment.Center
            };
            btnUpdateBadge.Click += OnUpdateBadgeClicked;

            updateControls.Children.Add(chkIncludePrereleases);
            updateControls.Children.Add(btnUpdateBadge);
            Grid.SetColumn(updateControls, 2);
            headerGrid.Children.Add(updateControls);

            Grid.SetRow(headerGrid, 0);
            rootGrid.Children.Add(headerGrid);

            // 1. Status Cards Row
            var statusGrid = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("*,10,*,10,*"),
                Margin = new Thickness(0, 0, 0, 10)
            };

            string pythonFolder = OperatingSystem.IsWindows() ? "python/win64" : "python/linux64";
            lblEnvStatus = CreateStatusCard(statusGrid, 0, $"TTS Environment ({pythonFolder})");
            lblDbStatus = CreateStatusCard(statusGrid, 2, "Quest Database (data/lotro.db)");
            lblPluginStatus = CreateStatusCard(statusGrid, 4, "LOTRO Lua Plugin (Plugins/TTS)");

            Grid.SetRow(statusGrid, 1);
            rootGrid.Children.Add(statusGrid);

            // 2. Settings & Start Panel
            var configBorder = new Border
            {
                Background = bgCard,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(6),
                Padding = new Thickness(14, 10, 14, 10),
                Margin = new Thickness(0, 0, 0, 10)
            };

            // Outer grid: Left is all settings (*), Right is the Start/Stop button (180px)
            var configOuterGrid = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("*,14,180")
            };

            var settingsPanel = new Grid
            {
                RowDefinitions = new RowDefinitions("Auto,Auto,Auto,Auto,Auto,Auto,Auto")
            };

            // Row 0: 4 dropdowns & volume slider
            var row0Grid = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("1.0*,8,1.15*,8,1.05*,8,0.9*")
            };

            // Dropdown 1: Game Client Lang
            cmbClientLang = CreateDropdown(row0Grid, 0, 0, "Game Client Language (OCR):", new[]
            {
                "de — Deutsch (German)",
                "en — English",
                "fr — Français (French)",
                "es — Español (LOTRO en Español)"
            });
            cmbClientLang.SelectionChanged += (s, e) => SaveConfig();

            // Dropdown 2: TTS Voice Lang
            cmbTtsLang = CreateDropdown(row0Grid, 0, 2, "Spoken TTS Voice Language:", new[]
            {
                "de — Deutsch (Native Voices)",
                "en — English (Native Voices)",
                "fr — Français (Native Voices)",
                "es — Español",
                "it — Italiano (Translated)",
                "nl — Nederlands (Translated)"
            });
            cmbTtsLang.SelectionChanged += (s, e) =>
            {
                PopulateNarratorVoices();
                SaveConfig();
                if (!isLoadingConfig && IsPiper) RefreshSystemStatus(checkDbAsync: false);
            };

            // Dropdown 3: Compute Mode (Vulkan entry is dynamically shown only when Qwen3-TTS is selected)
            cmbComputeMode = CreateDropdown(row0Grid, 0, 4, "Compute Mode:", new[]
            {
                "auto — Auto (GPU / Low-End / CPU)",
                "cuda — GPU (NVIDIA / AMD)",
                "low-gpu — Low-End GPU (<= 6 GB)",
                "cpu — CPU Only"
            });
            cmbComputeMode.SelectionChanged += (s, e) => SaveConfig();

            // Slider: Volume
            var volPanel = new StackPanel();
            lblVolumeTitle = new TextBlock
            {
                Text = "TTS Volume: 80%",
                FontSize = 11.5,
                Foreground = textMuted,
                Margin = new Thickness(0, 0, 0, 4)
            };
            sliderVolume = new Slider
            {
                Minimum = 0,
                Maximum = 100,
                Value = 80,
                VerticalAlignment = VerticalAlignment.Center
            };
            sliderVolume.PropertyChanged += (s, e) =>
            {
                if (e.Property.Name == nameof(Slider.Value))
                {
                    int v = (int)sliderVolume.Value;
                    currentVolume = v;
                    lblVolumeTitle.Text = $"TTS Volume: {v}%";
                    if (isLoadingConfig) return;

                    try { volumeDebounceCts?.Cancel(); } catch (ObjectDisposedException) { }
                    var cts = new CancellationTokenSource();
                    volumeDebounceCts = cts;
                    var token = cts.Token;

                    _ = Task.Run(async () =>
                    {
                        try
                        {
                            await Task.Delay(120, token);
                            if (token.IsCancellationRequested) return;
                            Dispatcher.UIThread.Post(SaveConfig);
                        }
                        catch (OperationCanceledException) { }
                        finally
                        {
                            cts.Dispose();
                        }
                    });
                }
            };
            volPanel.Children.Add(lblVolumeTitle);
            volPanel.Children.Add(sliderVolume);
            Grid.SetRow(volPanel, 0);
            Grid.SetColumn(volPanel, 6);
            row0Grid.Children.Add(volPanel);

            Grid.SetRow(row0Grid, 0);
            settingsPanel.Children.Add(row0Grid);

            // Row 1: TTS Engine selector + conditional Qwen3 Model selector (hidden unless Qwen3 is active)
            var engineRowPanel = new WrapPanel
            {
                Orientation = Orientation.Horizontal,
                Margin = new Thickness(0, 8, 0, 0),
                VerticalAlignment = VerticalAlignment.Center
            };

            var engineSubPanel = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                Spacing = 8,
                Margin = new Thickness(0, 0, 14, 0),
                VerticalAlignment = VerticalAlignment.Center
            };
            engineSubPanel.Children.Add(new TextBlock
            {
                Text = "TTS Engine:",
                FontSize = 11.5,
                Foreground = textMuted,
                VerticalAlignment = VerticalAlignment.Center
            });
            cmbTtsEngine = new ComboBox
            {
                Width = 290,
                FontSize = 12,
                VerticalAlignment = VerticalAlignment.Center,
                ItemsSource = new[]
                {
                    "omnivoice — OmniVoice (Quality)",
                    "qwen3 — Qwen3-TTS (CUDA / Vulkan / CPU)",
                    "piper — Piper (CPU narrator, no cloning)"
                },
                SelectedIndex = 0
            };
            cmbTtsEngine.SelectionChanged += (s, e) =>
            {
                bool isQwen = GetSelectedCode(cmbTtsEngine, "omnivoice") == "qwen3";
                if (pnlQwenModel != null) pnlQwenModel.IsVisible = isQwen;
                UpdateComputeModeItems(isQwen);
                if (chkNarratorMode != null)
                {
                    chkNarratorMode.IsEnabled = !IsPiper;
                    cmbNarratorVoice.IsEnabled = !IsPiper && chkNarratorMode.IsChecked == true;
                }
                SaveConfig();
                RefreshSystemStatus(checkDbAsync: false);
            };
            engineSubPanel.Children.Add(cmbTtsEngine);
            engineRowPanel.Children.Add(engineSubPanel);

            pnlQwenModel = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                Spacing = 8,
                IsVisible = false,
                VerticalAlignment = VerticalAlignment.Center
            };
            pnlQwenModel.Children.Add(new TextBlock
            {
                Text = "Qwen3 Model:",
                FontSize = 11.5,
                Foreground = textMuted,
                VerticalAlignment = VerticalAlignment.Center
            });
            cmbQwenModel = new ComboBox
            {
                Width = 210,
                FontSize = 12,
                VerticalAlignment = VerticalAlignment.Center,
                ItemsSource = new[]
                {
                    "0.6b — 0.6B (Fast / Low-VRAM)",
                    "1.7b — 1.7B (Higher Quality)"
                },
                SelectedIndex = 0
            };
            cmbQwenModel.SelectionChanged += (s, e) =>
            {
                SaveConfig();
                RefreshSystemStatus(checkDbAsync: false);
            };
            pnlQwenModel.Children.Add(cmbQwenModel);
            engineRowPanel.Children.Add(pnlQwenModel);

            Grid.SetRow(engineRowPanel, 1);
            settingsPanel.Children.Add(engineRowPanel);

            // Row 2: Middle Mouse trigger checkbox
            chkMiddleMouse = new CheckBox
            {
                Content = new TextBlock
                {
                    Text = "Enable Middle Mouse Button (Mouse 3) as In-Game Trigger / Stop Toggle (in addition to the LOTRO Plugin button)",
                    TextWrapping = TextWrapping.Wrap,
                    Foreground = textLight,
                    FontSize = 12
                },
                IsChecked = true,
                Margin = new Thickness(0, 6, 0, 0)
            };
            chkMiddleMouse.IsCheckedChanged += (s, e) => SaveConfig();
            Grid.SetRow(chkMiddleMouse, 2);
            settingsPanel.Children.Add(chkMiddleMouse);

            // Row 2: Narrator Mode Controls (left) + Speech Speed Slider (right)
            var row2Grid = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("3.2*,12,0.9*"),
                Margin = new Thickness(0, 6, 0, 0)
            };

            var narratorPanel = new WrapPanel
            {
                Orientation = Orientation.Horizontal,
                VerticalAlignment = VerticalAlignment.Center
            };

            chkNarratorMode = new CheckBox
            {
                Content = "Narrator Mode (Audiobook — single voice):",
                IsChecked = false,
                Foreground = textLight,
                FontSize = 12,
                Margin = new Thickness(0, 0, 8, 0),
                VerticalAlignment = VerticalAlignment.Center
            };
            chkNarratorMode.IsCheckedChanged += (s, e) =>
            {
                cmbNarratorVoice.IsEnabled = chkNarratorMode.IsChecked ?? false;
                SaveConfig();
            };

            cmbNarratorVoice = new ComboBox
            {
                Width = 210,
                IsEnabled = false,
                FontSize = 12,
                VerticalAlignment = VerticalAlignment.Center
            };
            cmbNarratorVoice.SelectionChanged += (s, e) => SaveConfig();

            narratorPanel.Children.Add(chkNarratorMode);
            narratorPanel.Children.Add(cmbNarratorVoice);
            Grid.SetColumn(narratorPanel, 0);
            row2Grid.Children.Add(narratorPanel);

            var speedPanel = new StackPanel
            {
                VerticalAlignment = VerticalAlignment.Center
            };
            lblSpeedTitle = new TextBlock
            {
                Text = "Speech Speed: 100%",
                FontSize = 11.5,
                Foreground = textMuted,
                Margin = new Thickness(0, 0, 0, 2)
            };
            sliderSpeed = new Slider
            {
                Minimum = 75,
                Maximum = 135,
                Value = 100,
                TickFrequency = 5,
                IsSnapToTickEnabled = true,
                VerticalAlignment = VerticalAlignment.Center
            };
            sliderSpeed.PropertyChanged += (s, e) =>
            {
                if (e.Property.Name == nameof(Slider.Value))
                {
                    int spd = Math.Clamp((int)(Math.Round(sliderSpeed.Value / 5.0) * 5), 75, 135);
                    currentSpeed = spd;
                    lblSpeedTitle.Text = $"Speech Speed: {spd}%";
                    if (isLoadingConfig) return;

                    try { speedDebounceCts?.Cancel(); } catch (ObjectDisposedException) { }
                    var cts = new CancellationTokenSource();
                    speedDebounceCts = cts;
                    var token = cts.Token;

                    _ = Task.Run(async () =>
                    {
                        try
                        {
                            await Task.Delay(120, token);
                            if (token.IsCancellationRequested) return;
                            Dispatcher.UIThread.Post(SaveConfig);
                        }
                        catch (OperationCanceledException) { }
                        finally
                        {
                            cts.Dispose();
                        }
                    });
                }
            };
            speedPanel.Children.Add(lblSpeedTitle);
            speedPanel.Children.Add(sliderSpeed);
            Grid.SetColumn(speedPanel, 2);
            row2Grid.Children.Add(speedPanel);

            Grid.SetRow(row2Grid, 3);
            settingsPanel.Children.Add(row2Grid);

            // Row 3: Queue Mode + Audio Ducking Controls (left) + LOTRO Ducking Level Slider (right)
            var row3Grid = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("3.2*,12,0.9*"),
                Margin = new Thickness(0, 6, 0, 0)
            };

            var row3CheckPanel = new WrapPanel
            {
                Orientation = Orientation.Horizontal,
                VerticalAlignment = VerticalAlignment.Center
            };

            chkQueueMode = new CheckBox
            {
                Content = "Queue Mode (Sequential Quests)",
                IsChecked = false,
                Foreground = textLight,
                FontSize = 12,
                Margin = new Thickness(0, 0, 16, 0),
                VerticalAlignment = VerticalAlignment.Center
            };
            chkQueueMode.IsCheckedChanged += (s, e) =>
            {
                UpdateServiceActionButtons();
                SaveConfig();
            };

            chkAudioDucking = new CheckBox
            {
                Content = "Audio Ducking (Lower LOTRO Volume)",
                IsChecked = true,
                Foreground = textLight,
                FontSize = 12,
                VerticalAlignment = VerticalAlignment.Center
            };
            ToolTip.SetTip(chkAudioDucking, "Automatically lowers LOTRO game audio to the configured level while TTS speaks, and restores it afterward.");
            chkAudioDucking.IsCheckedChanged += (s, e) =>
            {
                bool enabled = chkAudioDucking.IsChecked ?? true;
                audioDuckingEnabled = enabled;
                if (sliderDuckVolume != null) sliderDuckVolume.IsEnabled = enabled;
                if (!enabled)
                {
                    ThreadPool.QueueUserWorkItem(_ => RestoreAudioDuckImmediate());
                }
                SaveConfig();
            };

            row3CheckPanel.Children.Add(chkQueueMode);
            row3CheckPanel.Children.Add(chkAudioDucking);
            Grid.SetColumn(row3CheckPanel, 0);
            row3Grid.Children.Add(row3CheckPanel);

            var duckPanel = new StackPanel
            {
                VerticalAlignment = VerticalAlignment.Center
            };
            lblDuckTitle = new TextBlock
            {
                Text = "LOTRO Ducking: 35%",
                FontSize = 11.5,
                Foreground = textMuted,
                Margin = new Thickness(0, 0, 0, 2)
            };
            sliderDuckVolume = new Slider
            {
                Minimum = 0,
                Maximum = 100,
                Value = 35,
                TickFrequency = 5,
                IsSnapToTickEnabled = true,
                VerticalAlignment = VerticalAlignment.Center
            };
            sliderDuckVolume.PropertyChanged += (s, e) =>
            {
                if (e.Property.Name == nameof(Slider.Value))
                {
                    int dv = Math.Clamp((int)(Math.Round(sliderDuckVolume.Value / 5.0) * 5), 0, 100);
                    currentDuckVolume = dv;
                    lblDuckTitle.Text = $"LOTRO Ducking: {dv}%";
                    if (isLoadingConfig) return;

                    try { duckDebounceCts?.Cancel(); } catch (ObjectDisposedException) { }
                    var cts = new CancellationTokenSource();
                    duckDebounceCts = cts;
                    var token = cts.Token;

                    _ = Task.Run(async () =>
                    {
                        try
                        {
                            await Task.Delay(120, token);
                            if (token.IsCancellationRequested) return;
                            Dispatcher.UIThread.Post(SaveConfig);
                            if (audioDuckingEnabled && ProcessVolumeManager.IsLotroDucked)
                            {
                                ProcessVolumeManager.ApplyLotroDuckVolume(dv);
                            }
                        }
                        catch (OperationCanceledException) { }
                        finally
                        {
                            cts.Dispose();
                        }
                    });
                }
            };
            duckPanel.Children.Add(lblDuckTitle);
            duckPanel.Children.Add(sliderDuckVolume);
            Grid.SetColumn(duckPanel, 2);
            row3Grid.Children.Add(duckPanel);

            Grid.SetRow(row3Grid, 4);
            settingsPanel.Children.Add(row3Grid);

            // Row 5: Native Subtitle & Queue Overlay + Opt-In Idle Zone Pre-Generation
            var row5Grid = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("3.2*,12,0.9*"),
                Margin = new Thickness(0, 6, 0, 0)
            };

            var row5LeftPanel = new WrapPanel
            {
                Orientation = Orientation.Horizontal,
                VerticalAlignment = VerticalAlignment.Center
            };

            chkOverlayEnabled = new CheckBox
            {
                Content = "Subtitle & Queue Overlay",
                IsChecked = true,
                Foreground = textLight,
                FontSize = 12,
                Margin = new Thickness(0, 0, 8, 0),
                VerticalAlignment = VerticalAlignment.Center
            };
            ToolTip.SetTip(chkOverlayEnabled, "Displays a borderless always-on-top overlay with karaoke subtitles, NPC portrait, and quest queue (works in Borderless Windowed / Windowed mode).");
            chkOverlayEnabled.IsCheckedChanged += async (s, e) =>
            {
                bool enabled = chkOverlayEnabled.IsChecked ?? true;
                overlayConfig.Enabled = enabled;
                if (!isLoadingConfig)
                {
                    overlayWindow?.RefreshUi();
                    SaveConfig();

                    if (enabled)
                    {
                        try
                        {
                            await MessageDialog.ShowAsync(
                                this,
                                "Subtitle & Queue Overlay",
                                "Windowed Display Mode Required",
                                "For the subtitle overlay to stay visible on top of LOTRO, the game must be set to:\n\n" +
                                "• Full Screen (Windowed)  [Recommended]\n" +
                                "• or Windowed\n\n" +
                                "In LOTRO: Options → Graphics → Screen Mode.\n" +
                                "(Windows blocks desktop overlays in Exclusive Full Screen mode.)",
                                MessageDialogType.Information
                            );
                        }
                        catch { }
                    }
                }
            };

            cmbOverlayLayout = new ComboBox
            {
                Width = 148,
                FontSize = 11,
                Margin = new Thickness(0, 0, 6, 0),
                VerticalAlignment = VerticalAlignment.Center,
                ItemsSource = new[]
                {
                    "card — Compact Card",
                    "cinema — Bottom Subtitles"
                },
                SelectedIndex = 0
            };
            ToolTip.SetTip(cmbOverlayLayout, "Choose between Compact Card (top corner with portrait & queue) or Bottom Subtitles (classic dark centered movie/RPG subtitle bar).");
            cmbOverlayLayout.SelectionChanged += (s, e) =>
            {
                if (isLoadingConfig) return;
                string mode = GetSelectedCode(cmbOverlayLayout, "card");
                overlayConfig.LayoutMode = mode;
                overlayWindow?.SetLayoutMode(mode);
                SaveConfig();
            };

            btnOverlaySettings = new Button
            {
                Content = "Overlay Settings",
                FontSize = 11,
                Background = bgDark,
                Foreground = goldAccent,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                Padding = new Thickness(8, 2),
                Margin = new Thickness(0, 0, 14, 0),
                VerticalAlignment = VerticalAlignment.Center,
                Cursor = new Cursor(StandardCursorType.Hand),
                CornerRadius = new CornerRadius(4)
            };
            ToolTip.SetTip(btnOverlaySettings, "Open the live overlay preview and customize position, width, fonts, subtitle style, and click-through lock.");
            btnOverlaySettings.Click += (s, e) => EnsureOverlayWindow().OpenSettingsPreview();

            chkIdlePreGen = new CheckBox
            {
                Content = "Auto Pre-Gen Current Zone (Idle)",
                IsChecked = false,
                Foreground = textLight,
                FontSize = 12,
                VerticalAlignment = VerticalAlignment.Center
            };
            ToolTip.SetTip(chkIdlePreGen, "Opt-in: while you play and TTS is idle, pre-generates remaining dialogues in your current quest zone in the background (current NPC first). Yields immediately when you trigger a dialogue.");
            chkIdlePreGen.IsCheckedChanged += (s, e) =>
            {
                idlePreGenEnabled = chkIdlePreGen.IsChecked ?? false;
                if (!isLoadingConfig)
                {
                    SaveConfig();
                    if (isServiceRunning)
                        SendServiceIpcCommand(idlePreGenEnabled ? "IDLE_PREGEN:1" : "IDLE_PREGEN:0");
                }
            };

            row5LeftPanel.Children.Add(chkOverlayEnabled);
            row5LeftPanel.Children.Add(cmbOverlayLayout);
            row5LeftPanel.Children.Add(btnOverlaySettings);
            row5LeftPanel.Children.Add(chkIdlePreGen);
            Grid.SetColumn(row5LeftPanel, 0);
            row5Grid.Children.Add(row5LeftPanel);

            lblZonePreGenStatus = new TextBlock
            {
                Text = "Zone: —",
                FontSize = 11,
                Foreground = textMuted,
                VerticalAlignment = VerticalAlignment.Center,
                HorizontalAlignment = HorizontalAlignment.Right,
                TextTrimming = TextTrimming.CharacterEllipsis
            };
            Grid.SetColumn(lblZonePreGenStatus, 2);
            row5Grid.Children.Add(lblZonePreGenStatus);

            Grid.SetRow(row5Grid, 5);
            settingsPanel.Children.Add(row5Grid);

            // Row 6: Optional Fallback Character Profile (used for Live TTS & Pre-Gen when Lua Plugin is inactive)
            var row6Panel = new WrapPanel
            {
                Orientation = Orientation.Horizontal,
                Margin = new Thickness(0, 6, 0, 0),
                VerticalAlignment = VerticalAlignment.Center
            };

            var lblCharTitle = new TextBlock
            {
                Text = "Character (Fallback):",
                FontSize = 11.5,
                Foreground = textMuted,
                VerticalAlignment = VerticalAlignment.Center,
                Margin = new Thickness(0, 0, 8, 0)
            };
            ToolTip.SetTip(lblCharTitle, "Optional character profile used for ${PLAYER}/${RACE}/${CLASS} in live TTS and Pre-Generation when the LOTRO Lua plugin is not active. Overridden automatically by live Script.log plugin data when available.");

            txtPlayerName = new TextBox
            {
                PlaceholderText = "Player Name (optional)",
                Width = 155,
                FontSize = 11.5,
                MinHeight = 26,
                Padding = new Thickness(6, 3),
                Margin = new Thickness(0, 0, 6, 0),
                VerticalAlignment = VerticalAlignment.Center
            };
            ToolTip.SetTip(txtPlayerName, "Fallback character name spoken instead of 'friend' when the LOTRO Lua plugin is inactive.");
            txtPlayerName.TextChanged += (s, e) =>
            {
                if (isLoadingConfig) return;
                try { playerSaveDebounceCts?.Cancel(); } catch (ObjectDisposedException) { }
                var cts = new CancellationTokenSource();
                playerSaveDebounceCts = cts;
                var token = cts.Token;
                _ = Task.Run(async () =>
                {
                    try
                    {
                        await Task.Delay(250, token);
                        if (token.IsCancellationRequested) return;
                        Dispatcher.UIThread.Post(SaveConfig);
                    }
                    catch (OperationCanceledException) { }
                    finally { cts.Dispose(); }
                });
            };

            cmbPlayerRace = new ComboBox
            {
                Width = 122,
                FontSize = 11.5,
                Margin = new Thickness(0, 0, 6, 0),
                VerticalAlignment = VerticalAlignment.Center,
                ItemsSource = new[]
                {
                    "Race: Auto",
                    "Man",
                    "Elf",
                    "Dwarf",
                    "Hobbit",
                    "Beorning",
                    "High Elf",
                    "Stout-axe",
                    "River Hobbit"
                },
                SelectedIndex = 0
            };
            cmbPlayerRace.SelectionChanged += (s, e) => SaveConfig();

            cmbPlayerGender = new ComboBox
            {
                Width = 90,
                FontSize = 11.5,
                Margin = new Thickness(0, 0, 6, 0),
                VerticalAlignment = VerticalAlignment.Center,
                ItemsSource = new[]
                {
                    "Auto",
                    "M — Male",
                    "F — Female"
                },
                SelectedIndex = 0
            };
            cmbPlayerGender.SelectionChanged += (s, e) => SaveConfig();

            cmbPlayerClass = new ComboBox
            {
                Width = 132,
                FontSize = 11.5,
                VerticalAlignment = VerticalAlignment.Center,
                ItemsSource = new[]
                {
                    "Class: Auto",
                    "Burglar",
                    "Captain",
                    "Champion",
                    "Guardian",
                    "Hunter",
                    "Lore-Master",
                    "Minstrel",
                    "Rune-keeper",
                    "Warden",
                    "Beorning",
                    "Brawler",
                    "Mariner"
                },
                SelectedIndex = 0
            };
            cmbPlayerClass.SelectionChanged += (s, e) => SaveConfig();

            row6Panel.Children.Add(lblCharTitle);
            row6Panel.Children.Add(txtPlayerName);
            row6Panel.Children.Add(cmbPlayerRace);
            row6Panel.Children.Add(cmbPlayerGender);
            row6Panel.Children.Add(cmbPlayerClass);

            Grid.SetRow(row6Panel, 6);
            settingsPanel.Children.Add(row6Panel);

            Grid.SetColumn(settingsPanel, 0);
            configOuterGrid.Children.Add(settingsPanel);

            // Start/Stop + Replay + Skip action buttons in dedicated right column
            var actionColGrid = new Grid
            {
                RowDefinitions = new RowDefinitions("*,6,Auto,6,Auto")
            };

            btnStartStop = new Button
            {
                Content = "START LOTRO-TTS",
                Background = greenOk,
                Foreground = Brushes.White,
                FontWeight = FontWeight.Bold,
                FontSize = 13,
                HorizontalAlignment = HorizontalAlignment.Stretch,
                VerticalAlignment = VerticalAlignment.Stretch,
                HorizontalContentAlignment = HorizontalAlignment.Center,
                VerticalContentAlignment = VerticalAlignment.Center,
                Cursor = new Cursor(StandardCursorType.Hand),
                CornerRadius = new CornerRadius(4)
            };
            btnStartStop.Click += OnStartStopClicked;
            Grid.SetRow(btnStartStop, 0);
            actionColGrid.Children.Add(btnStartStop);

            btnReplayLast = CreateSideActionButton("Replay Last", OnReplayLastClicked);
            Grid.SetRow(btnReplayLast, 2);
            actionColGrid.Children.Add(btnReplayLast);

            btnSkipNext = CreateSideActionButton("Skip / Next", OnSkipNextClicked);
            Grid.SetRow(btnSkipNext, 4);
            actionColGrid.Children.Add(btnSkipNext);

            UpdateHotkeyTooltips();

            Grid.SetColumn(actionColGrid, 2);
            configOuterGrid.Children.Add(actionColGrid);

            configBorder.Child = configOuterGrid;
            Grid.SetRow(configBorder, 2);
            rootGrid.Children.Add(configBorder);

            // 3. Maintenance & Tools Bar
            var toolsGrid = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("*,6,*,6,*,6,*,6,*,6,*"),
                Margin = new Thickness(0, 0, 0, 10)
            };

            btnSetupAi = CreateToolButton(toolsGrid, 0, "Setup TTS (GPU/CPU)", OnSetupAiClicked);
            btnRebuildDb = CreateToolButton(toolsGrid, 2, "Build Quest DB", OnRebuildDbClicked);
            btnUpdateSources = CreateToolButton(toolsGrid, 4, "Update Data & DB", OnUpdateSourcesClicked);
            btnInstallPlugin = CreateToolButton(toolsGrid, 6, "Install LOTRO Plugin", OnInstallPluginClicked);
            btnTestSpeech = CreateToolButton(toolsGrid, 8, "Test Voice Output", OnTestSpeechClicked);
            btnPreGenZone = CreateToolButton(toolsGrid, 10, "Pre-Generate Zone", OnPreGenZoneClicked);
            ToolTip.SetTip(btnPreGenZone, "Pre-synthesize quest dialogues & karaoke subtitles for entire zones or quest packs into the OGG/Opus cache.");

            Grid.SetRow(toolsGrid, 3);
            rootGrid.Children.Add(toolsGrid);

            // 4. Live Output Console
            var logBorder = new Border
            {
                Background = bgLog,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(4),
                Padding = new Thickness(8)
            };

            logScrollViewer = new ScrollViewer
            {
                HorizontalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Disabled,
                VerticalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Auto
            };

            logTextBlock = new SelectableTextBlock
            {
                FontFamily = FontFamily.Parse("Consolas, monospace"),
                FontSize = 12,
                TextWrapping = TextWrapping.Wrap,
                Foreground = textLight,
                SelectionBrush = new SolidColorBrush(Color.Parse("#3B6E8C"))
            };

            logScrollViewer.Content = logTextBlock;
            logBorder.Child = logScrollViewer;
            Grid.SetRow(logBorder, 4);
            rootGrid.Children.Add(logBorder);

            // 5. Console Bottom Actions (Report Voice/Bug on left | Copy Log / Clear on right)
            var logBottomGrid = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"),
                Margin = new Thickness(0, 6, 0, 0)
            };

            var reportActions = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                VerticalAlignment = VerticalAlignment.Center,
                Spacing = 8
            };
            btnReportIssue = new Button
            {
                Content = "Report Voice / Bug",
                FontSize = 11,
                Background = bgCard,
                Foreground = goldAccent,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                Padding = new Thickness(10, 2),
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            ToolTip.SetTip(btnReportIssue, "Report a bad reference voice, wrong NPC race/gender mapping, pronunciation issue, or general bug.");
            btnReportIssue.Click += OnReportIssueClicked;

            lblLastVoiceHint = new TextBlock
            {
                Text = "No dialogue spoken yet (general reports always available)",
                FontSize = 11,
                Foreground = textMuted,
                VerticalAlignment = VerticalAlignment.Center
            };

            reportActions.Children.Add(btnReportIssue);
            reportActions.Children.Add(lblLastVoiceHint);
            Grid.SetColumn(reportActions, 0);
            logBottomGrid.Children.Add(reportActions);

            var logActions = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                HorizontalAlignment = HorizontalAlignment.Right,
                Spacing = 8
            };
            var btnCopyLog = new Button
            {
                Content = "Copy Log",
                FontSize = 11,
                Background = bgCard,
                Foreground = textMuted,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                Padding = new Thickness(8, 2),
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            btnCopyLog.Click += async (s, e) =>
            {
                var sb = new StringBuilder();
                if (logTextBlock.Inlines != null)
                {
                    foreach (var inline in logTextBlock.Inlines)
                    {
                        if (inline is Run r && !string.IsNullOrEmpty(r.Text))
                            sb.Append(r.Text);
                    }
                }
                if (Clipboard != null)
                {
                    var dt = new DataTransfer();
                    dt.Add(DataTransferItem.CreateText(sb.ToString()));
                    await Clipboard.SetDataAsync(dt);
                }
            };
            var btnClearLog = new Button
            {
                Content = "Clear Log",
                FontSize = 11,
                Background = bgCard,
                Foreground = textMuted,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                Padding = new Thickness(8, 2),
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            btnClearLog.Click += (s, e) =>
            {
                logTextBlock.Inlines?.Clear();
                lock (logHistoryLock) recentLogLines.Clear();
            };

            logActions.Children.Add(btnCopyLog);
            logActions.Children.Add(btnClearLog);
            Grid.SetColumn(logActions, 2);
            logBottomGrid.Children.Add(logActions);
            Grid.SetRow(logBottomGrid, 5);
            rootGrid.Children.Add(logBottomGrid);

            Content = rootGrid;
        }

        private TextBlock CreateStatusCard(Grid parent, int col, string title)
        {
            var border = new Border
            {
                Background = bgCard,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(6),
                Padding = new Thickness(12, 8)
            };
            var stack = new StackPanel();
            var lblTitle = new TextBlock
            {
                Text = title,
                FontSize = 11.5,
                Foreground = textMuted,
                Margin = new Thickness(0, 0, 0, 4)
            };
            var lblValue = new TextBlock
            {
                Text = "Checking...",
                FontSize = 13,
                FontWeight = FontWeight.Bold,
                Foreground = textLight
            };
            stack.Children.Add(lblTitle);
            stack.Children.Add(lblValue);
            border.Child = stack;

            Grid.SetColumn(border, col);
            parent.Children.Add(border);
            return lblValue;
        }

        private ComboBox CreateDropdown(Grid parent, int row, int col, string label, string[] items)
        {
            var stack = new StackPanel();
            var lbl = new TextBlock
            {
                Text = label,
                FontSize = 11.5,
                Foreground = textMuted,
                Margin = new Thickness(0, 0, 0, 4)
            };
            var cmb = new ComboBox
            {
                ItemsSource = items,
                SelectedIndex = 0,
                HorizontalAlignment = HorizontalAlignment.Stretch
            };
            stack.Children.Add(lbl);
            stack.Children.Add(cmb);

            Grid.SetRow(stack, row);
            Grid.SetColumn(stack, col);
            parent.Children.Add(stack);
            return cmb;
        }

        private Button CreateToolButton(Grid parent, int col, string text, EventHandler<Avalonia.Interactivity.RoutedEventArgs> onClick)
        {
            var btn = new Button
            {
                Content = text,
                Background = bgCard,
                Foreground = textLight,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                FontSize = 12,
                HorizontalAlignment = HorizontalAlignment.Stretch,
                HorizontalContentAlignment = HorizontalAlignment.Center,
                Padding = new Thickness(8, 6),
                Cursor = new Cursor(StandardCursorType.Hand),
                CornerRadius = new CornerRadius(4)
            };
            btn.Click += onClick;
            Grid.SetColumn(btn, col);
            parent.Children.Add(btn);
            return btn;
        }

        private Button CreateSideActionButton(string text, EventHandler<Avalonia.Interactivity.RoutedEventArgs> onClick)
        {
            var btn = new Button
            {
                Content = text,
                Background = bgDark,
                Foreground = textLight,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                FontSize = 12,
                Padding = new Thickness(8, 5),
                HorizontalAlignment = HorizontalAlignment.Stretch,
                HorizontalContentAlignment = HorizontalAlignment.Center,
                VerticalContentAlignment = VerticalAlignment.Center,
                IsEnabled = false,
                Cursor = new Cursor(StandardCursorType.Hand),
                CornerRadius = new CornerRadius(4)
            };
            btn.Click += onClick;
            return btn;
        }

        private void UpdateHotkeyTooltips()
        {
            string stopLabel = string.IsNullOrWhiteSpace(stopHotkey) ? "PAUSE" : stopHotkey.ToUpperInvariant();
            string replayLabel = !string.IsNullOrWhiteSpace(replayHotkey) && replayHotkey is not ("none" or "off" or "disabled")
                ? replayHotkey.ToUpperInvariant()
                : "";
            string skipLabel = !string.IsNullOrWhiteSpace(skipHotkey) && skipHotkey is not ("none" or "off" or "disabled")
                ? skipHotkey.ToUpperInvariant()
                : "";

            if (chkQueueMode != null)
            {
                string skipPart = !string.IsNullOrEmpty(skipLabel)
                    ? $"Pressing [{skipLabel}] or 'Skip / Next' jumps to the next queued quest. "
                    : "";
                ToolTip.SetTip(
                    chkQueueMode,
                    $"Plays triggered quests one after another in order instead of interrupting. {skipPart}Pressing [{stopLabel}] stops playback and clears the queue."
                );
            }

            if (btnReplayLast != null)
            {
                string keyNote = !string.IsNullOrEmpty(replayLabel)
                    ? $"in-game hotkey: {replayLabel}, "
                    : "";
                ToolTip.SetTip(
                    btnReplayLast,
                    $"Replay the last spoken dialogue from cache ({keyNote}customizable via 'replay_hotkey' in config.json)."
                );
            }

            if (btnSkipNext != null)
            {
                string keyNote = !string.IsNullOrEmpty(skipLabel)
                    ? $"in-game hotkey: {skipLabel}, "
                    : "";
                ToolTip.SetTip(
                    btnSkipNext,
                    $"Skip the current dialogue and start the next queued quest (Queue Mode only; {keyNote}customizable via 'skip_hotkey' in config.json)."
                );
            }
        }

        private void UpdateServiceActionButtons()
        {
            bool runningReady = isServiceRunning && !isTaskRunning;
            if (btnReplayLast != null) btnReplayLast.IsEnabled = runningReady;
            if (btnSkipNext != null) btnSkipNext.IsEnabled = runningReady && (chkQueueMode?.IsChecked ?? false);
        }

        private void AppendLog(string line, IBrush? color = null)
        {
            if (string.IsNullOrEmpty(line)) return;
            lock (logHistoryLock)
            {
                recentLogLines.Add(line);
                if (recentLogLines.Count > 60)
                    recentLogLines.RemoveAt(0);
            }
            Dispatcher.UIThread.Post(() =>
            {
                var brush = color;
                if (brush == null)
                {
                    if (line.Contains("] WARNING:", StringComparison.Ordinal) ||
                        line.StartsWith("WARNING:", StringComparison.Ordinal))
                    {
                        brush = amberWarn;
                    }
                    else if (line.Contains("] ERROR:", StringComparison.Ordinal) ||
                             line.Contains("] CRITICAL:", StringComparison.Ordinal) ||
                             line.StartsWith("ERROR:", StringComparison.Ordinal))
                    {
                        brush = redStop;
                    }
                    else
                    {
                        brush = textLight;
                    }
                }
                if (logTextBlock.Inlines != null)
                {
                    logTextBlock.Inlines.Add(new Run { Text = line + "\n", Foreground = brush });
                    if (logTextBlock.Inlines.Count > 3000)
                    {
                        for (int i = 0; i < 200; i++) logTextBlock.Inlines.RemoveAt(0);
                    }
                }
                logScrollViewer.ScrollToEnd();
            });
        }

        private string GetSelectedCode(ComboBox cmb, string fallback)
        {
            if (cmb.SelectedItem is string s)
            {
                int idx = s.IndexOf(' ');
                return idx > 0 ? s.Substring(0, idx).Trim() : fallback;
            }
            return fallback;
        }

        private void SelectByPrefix(ComboBox cmb, string code)
        {
            if (string.IsNullOrEmpty(code) || cmb.ItemsSource == null) return;
            int idx = 0;
            foreach (var item in cmb.ItemsSource)
            {
                if (item is string s && s.StartsWith(code + " ", StringComparison.OrdinalIgnoreCase))
                {
                    cmb.SelectedIndex = idx;
                    return;
                }
                idx++;
            }
        }

        private void LoadSavedWindowSize()
        {
            try
            {
                if (File.Exists(configPath))
                {
                    string json = File.ReadAllText(configPath, Encoding.UTF8);
                    using var doc = JsonDocument.Parse(json);
                    var root = doc.RootElement;

                    if (root.TryGetProperty("window_width", out var ww) && ww.TryGetDouble(out double w) && w >= MinWidth)
                    {
                        savedNormalWidth = w;
                    }
                    if (root.TryGetProperty("window_height", out var wh) && wh.TryGetDouble(out double h) && h >= MinHeight)
                    {
                        savedNormalHeight = h;
                    }
                    if (root.TryGetProperty("window_maximized", out var wm) && wm.ValueKind == JsonValueKind.True)
                    {
                        savedIsMaximized = true;
                    }
                }
            }
            catch { }
        }

        private void LoadConfig()
        {
            try
            {
                if (File.Exists(configPath))
                {
                    string json = File.ReadAllText(configPath, Encoding.UTF8);
                    using var doc = JsonDocument.Parse(json);
                    var root = doc.RootElement;

                    if (root.TryGetProperty("game_lang", out var g) || root.TryGetProperty("client_lang", out g))
                        SelectByPrefix(cmbClientLang, g.GetString()?.ToLowerInvariant() ?? "de");

                    if (root.TryGetProperty("tts_lang", out var t))
                        SelectByPrefix(cmbTtsLang, t.GetString()?.ToLowerInvariant() ?? "de");

                    string savedComputeMode = "auto";
                    if (root.TryGetProperty("compute_mode", out var cm))
                    {
                        savedComputeMode = (cm.GetString() ?? "auto").Trim().ToLowerInvariant();
                        if (savedComputeMode is "low_vram" or "low-vram" or "low_gpu" or "low-end" or "low_end")
                            savedComputeMode = "low-gpu";
                    }

                    if (root.TryGetProperty("tts_engine", out var te))
                    {
                        string engCode = (te.GetString() ?? "omnivoice").Trim().ToLowerInvariant();
                        SelectByPrefix(cmbTtsEngine, engCode.StartsWith("qwen") ? "qwen3" : engCode == "piper" ? "piper" : "omnivoice");
                    }
                    if (root.TryGetProperty("qwen_model", out var qmProp))
                    {
                        string qmCode = (qmProp.GetString() ?? "0.6b").Trim().ToLowerInvariant();
                        SelectByPrefix(cmbQwenModel, qmCode.Contains("1.7") ? "1.7b" : "0.6b");
                    }
                    bool isQwenLoaded = GetSelectedCode(cmbTtsEngine, "omnivoice") == "qwen3";
                    if (pnlQwenModel != null)
                    {
                        pnlQwenModel.IsVisible = isQwenLoaded;
                    }
                    UpdateComputeModeItems(isQwenLoaded, savedComputeMode);

                    if (root.TryGetProperty("volume", out var v) && v.TryGetInt32(out int vol))
                    {
                        currentVolume = Math.Clamp(vol, 0, 100);
                        sliderVolume.Value = currentVolume;
                        lblVolumeTitle.Text = $"TTS Volume: {currentVolume}%";
                    }

                    if (root.TryGetProperty("speech_speed", out var sp) && sp.TryGetInt32(out int spd))
                    {
                        currentSpeed = Math.Clamp((int)(Math.Round(spd / 5.0) * 5), 75, 135);
                        sliderSpeed.Value = currentSpeed;
                        lblSpeedTitle.Text = $"Speech Speed: {currentSpeed}%";
                    }

                    if (root.TryGetProperty("paragraph_pause_ms", out var pp) && pp.TryGetInt32(out int ppMs))
                    {
                        paragraphPauseMs = Math.Clamp(ppMs, 0, 3000);
                    }

                    if (root.TryGetProperty("stop_hotkey", out var sh) && !string.IsNullOrWhiteSpace(sh.GetString()))
                    {
                        stopHotkey = sh.GetString()!.ToLowerInvariant().Trim();
                    }

                    if (root.TryGetProperty("replay_hotkey", out var rh) && rh.ValueKind == JsonValueKind.String)
                    {
                        replayHotkey = (rh.GetString() ?? "").ToLowerInvariant().Trim();
                    }

                    if (root.TryGetProperty("skip_hotkey", out var skh) && skh.ValueKind == JsonValueKind.String)
                    {
                        skipHotkey = (skh.GetString() ?? "").ToLowerInvariant().Trim();
                    }

                    if (root.TryGetProperty("queue_mode", out var qm) && (qm.ValueKind == JsonValueKind.True || qm.ValueKind == JsonValueKind.False))
                    {
                        if (chkQueueMode != null) chkQueueMode.IsChecked = qm.GetBoolean();
                    }

                    if (root.TryGetProperty("audio_ducking", out var ad) && (ad.ValueKind == JsonValueKind.True || ad.ValueKind == JsonValueKind.False))
                    {
                        audioDuckingEnabled = ad.GetBoolean();
                        if (chkAudioDucking != null) chkAudioDucking.IsChecked = audioDuckingEnabled;
                        if (sliderDuckVolume != null) sliderDuckVolume.IsEnabled = audioDuckingEnabled;
                    }

                    if (root.TryGetProperty("duck_volume", out var dv) && dv.TryGetInt32(out int duckPct))
                    {
                        currentDuckVolume = Math.Clamp((int)(Math.Round(duckPct / 5.0) * 5), 0, 100);
                        if (sliderDuckVolume != null) sliderDuckVolume.Value = currentDuckVolume;
                        if (lblDuckTitle != null) lblDuckTitle.Text = $"LOTRO Ducking: {currentDuckVolume}%";
                    }

                    if (root.TryGetProperty("narrator_mode", out var nm) && (nm.ValueKind == JsonValueKind.True || nm.ValueKind == JsonValueKind.False))
                    {
                        bool isNarrator = nm.GetBoolean();
                        chkNarratorMode.IsChecked = isNarrator;
                        cmbNarratorVoice.IsEnabled = isNarrator && !IsPiper;
                    }

                    if (root.TryGetProperty("narrator_voice", out var nv) && !string.IsNullOrWhiteSpace(nv.GetString()))
                    {
                        savedNarratorVoice = nv.GetString()!.Trim();
                        SelectNarratorVoice(savedNarratorVoice);
                    }

                    if (root.TryGetProperty("middle_mouse", out var mm) && (mm.ValueKind == JsonValueKind.True || mm.ValueKind == JsonValueKind.False))
                    {
                        if (chkMiddleMouse != null) chkMiddleMouse.IsChecked = mm.GetBoolean();
                    }

                    if (root.TryGetProperty("include_prereleases", out var ip) && (ip.ValueKind == JsonValueKind.True || ip.ValueKind == JsonValueKind.False))
                    {
                        includePrereleases = ip.GetBoolean();
                        if (chkIncludePrereleases != null) chkIncludePrereleases.IsChecked = includePrereleases;
                    }

                    if (root.TryGetProperty("dismissed_qwen3_notice", out var dqn) && (dqn.ValueKind == JsonValueKind.True || dqn.ValueKind == JsonValueKind.False))
                    {
                        dismissedQwen3Notice = dqn.GetBoolean();
                    }

                    if (root.TryGetProperty("report_endpoint", out var reProp) && reProp.ValueKind == JsonValueKind.String)
                    {
                        savedReportEndpoint = (reProp.GetString() ?? "").Trim();
                    }

                    if (root.TryGetProperty("idle_pregen_enabled", out var ipg) && (ipg.ValueKind == JsonValueKind.True || ipg.ValueKind == JsonValueKind.False))
                    {
                        idlePreGenEnabled = ipg.GetBoolean();
                        if (chkIdlePreGen != null) chkIdlePreGen.IsChecked = idlePreGenEnabled;
                    }

                    if (root.TryGetProperty("player_name", out var pnp) && pnp.ValueKind == JsonValueKind.String)
                    {
                        if (txtPlayerName != null) txtPlayerName.Text = (pnp.GetString() ?? "").Trim();
                    }
                    if (root.TryGetProperty("player_race", out var prp) && prp.ValueKind == JsonValueKind.String)
                    {
                        SelectExactOrFirst(cmbPlayerRace, (prp.GetString() ?? "").Trim());
                    }
                    if (root.TryGetProperty("player_gender", out var pgp) && pgp.ValueKind == JsonValueKind.String)
                    {
                        string gVal = (pgp.GetString() ?? "").Trim().ToUpperInvariant();
                        if (gVal.StartsWith("F")) cmbPlayerGender.SelectedIndex = 2;
                        else if (gVal.StartsWith("M")) cmbPlayerGender.SelectedIndex = 1;
                        else cmbPlayerGender.SelectedIndex = 0;
                    }
                    if (root.TryGetProperty("player_class", out var pcp) && pcp.ValueKind == JsonValueKind.String)
                    {
                        SelectExactOrFirst(cmbPlayerClass, (pcp.GetString() ?? "").Trim());
                    }

                    if (root.TryGetProperty("overlay", out var ovProp) && ovProp.ValueKind == JsonValueKind.Object)
                    {
                        overlayConfig = OverlayConfig.FromJsonElement(ovProp);
                    }
                    else
                    {
                        overlayConfig = new OverlayConfig();
                        if (root.TryGetProperty("overlay_enabled", out var oe) && (oe.ValueKind == JsonValueKind.True || oe.ValueKind == JsonValueKind.False))
                            overlayConfig.Enabled = oe.GetBoolean();
                        if (root.TryGetProperty("show_subtitles", out var ss) && (ss.ValueKind == JsonValueKind.True || ss.ValueKind == JsonValueKind.False))
                            overlayConfig.ShowSubtitles = ss.GetBoolean();
                    }
                    if (chkOverlayEnabled != null) chkOverlayEnabled.IsChecked = overlayConfig.Enabled;
                    if (cmbOverlayLayout != null) SelectByPrefix(cmbOverlayLayout, overlayConfig.LayoutMode);

                    UpdateHotkeyTooltips();
                }
                else
                {
                    SaveConfig();
                }
            }
            catch { }
        }

        private void PopulateNarratorVoices()
        {
            if (cmbNarratorVoice == null || cmbTtsLang == null) return;
            string ttsLang = GetSelectedCode(cmbTtsLang, "en");
            string voicesDir = Path.Combine(baseDir, "data", "voices");
            string langFolder = (ttsLang == "de" || ttsLang == "fr") ? ttsLang : "en";
            string indexFile = Path.Combine(voicesDir, langFolder, "voice_index.json");

            var items = new List<string>();
            string currentSelectedId = GetSelectedVoiceId(cmbNarratorVoice, savedNarratorVoice);

            if (File.Exists(indexFile))
            {
                try
                {
                    using var doc = JsonDocument.Parse(File.ReadAllText(indexFile, Encoding.UTF8));
                    var root = doc.RootElement;
                    if (root.ValueKind == JsonValueKind.Array)
                    {
                        var seen = new HashSet<string>();
                        foreach (var el in root.EnumerateArray())
                        {
                            if (el.TryGetProperty("voice_id", out var vidElem))
                            {
                                string vid = vidElem.GetString() ?? "";
                                if (!string.IsNullOrEmpty(vid) && seen.Add(vid))
                                {
                                    string npc = el.TryGetProperty("npc_name", out var n) ? n.GetString() ?? "" : "";
                                    string cat = el.TryGetProperty("category", out var c) ? c.GetString() ?? "" : "";
                                    string label = string.IsNullOrEmpty(npc) ? $"{vid} ({cat})" : $"{vid} — {npc} ({cat})";
                                    items.Add(label);
                                }
                            }
                        }
                    }
                }
                catch { }
            }

            if (items.Count == 0)
            {
                items.Add("man_male_1 — Horn / Narrator (man_male)");
                items.Add("man_male_15 — Athelward (man_male)");
                items.Add("elf_female_1 — Fimloth (elf_female)");
                items.Add("hobbit_male_1 — Pippin (hobbit_male)");
            }

            cmbNarratorVoice.ItemsSource = items;
            SelectNarratorVoice(currentSelectedId);
        }

        private void SelectNarratorVoice(string voiceId)
        {
            if (cmbNarratorVoice?.ItemsSource is IList<string> items)
            {
                for (int i = 0; i < items.Count; i++)
                {
                    if (items[i].StartsWith(voiceId + " ", StringComparison.OrdinalIgnoreCase)
                        || items[i].StartsWith(voiceId + "—", StringComparison.OrdinalIgnoreCase)
                        || items[i].Equals(voiceId, StringComparison.OrdinalIgnoreCase))
                    {
                        cmbNarratorVoice.SelectedIndex = i;
                        return;
                    }
                }
                if (items.Count > 0) cmbNarratorVoice.SelectedIndex = 0;
            }
        }

        private static string GetSelectedVoiceId(ComboBox cmb, string defaultVoice = "man_male_1")
        {
            if (cmb?.SelectedItem is string s)
            {
                int sep = s.IndexOf('—');
                if (sep > 0) return s.Substring(0, sep).Trim();
                int space = s.IndexOf(' ');
                if (space > 0) return s.Substring(0, space).Trim();
                return s.Trim();
            }
            return defaultVoice;
        }

        private void SaveConfig()
        {
            if (isLoadingConfig) return;
            try
            {
                string gameLang = GetSelectedCode(cmbClientLang, "de");
                string ttsLang = GetSelectedCode(cmbTtsLang, "de");
                string computeMode = GetSelectedCode(cmbComputeMode, "auto");
                string ttsEngine = GetSelectedCode(cmbTtsEngine, "omnivoice");
                string qwenModel = GetSelectedCode(cmbQwenModel, "0.6b");
                int volume = (int)sliderVolume.Value;
                int speechSpeed = Math.Clamp((int)(Math.Round(sliderSpeed.Value / 5.0) * 5), 75, 135);
                bool middleMouse = chkMiddleMouse?.IsChecked ?? true;
                bool queueMode = chkQueueMode?.IsChecked ?? false;
                bool audioDucking = chkAudioDucking?.IsChecked ?? true;
                int duckVolume = Math.Clamp((int)(Math.Round(sliderDuckVolume.Value / 5.0) * 5), 0, 100);
                bool narratorMode = chkNarratorMode?.IsChecked ?? false;
                string narratorVoice = GetSelectedVoiceId(cmbNarratorVoice, savedNarratorVoice);
                savedNarratorVoice = narratorVoice;

                if (WindowState == WindowState.Maximized)
                {
                    savedIsMaximized = true;
                }
                else
                {
                    savedIsMaximized = false;
                    if (Bounds.Width >= MinWidth) savedNormalWidth = Bounds.Width;
                    else if (Width >= MinWidth) savedNormalWidth = Width;

                    if (Bounds.Height >= MinHeight) savedNormalHeight = Bounds.Height;
                    else if (Height >= MinHeight) savedNormalHeight = Height;
                }

                var data = new Dictionary<string, object?>
                {
                    ["version"] = AppVersion,
                    ["game_lang"] = gameLang,
                    ["tts_lang"] = ttsLang,
                    ["compute_mode"] = computeMode,
                    ["tts_engine"] = ttsEngine,
                    ["qwen_model"] = qwenModel,
                    ["volume"] = volume,
                    ["speech_speed"] = speechSpeed,
                    ["paragraph_pause_ms"] = paragraphPauseMs,
                    ["stop_hotkey"] = stopHotkey,
                    ["replay_hotkey"] = replayHotkey,
                    ["skip_hotkey"] = skipHotkey,
                    ["middle_mouse"] = middleMouse,
                    ["queue_mode"] = queueMode,
                    ["audio_ducking"] = audioDucking,
                    ["duck_volume"] = duckVolume,
                    ["narrator_mode"] = narratorMode,
                    ["narrator_voice"] = narratorVoice,
                    ["include_prereleases"] = includePrereleases,
                    ["dismissed_qwen3_notice"] = dismissedQwen3Notice,
                    ["idle_pregen_enabled"] = idlePreGenEnabled,
                    ["player_name"] = (txtPlayerName?.Text ?? "").Trim(),
                    ["player_race"] = GetSelectedOptionalText(cmbPlayerRace),
                    ["player_gender"] = GetSelectedGenderCode(cmbPlayerGender),
                    ["player_class"] = GetSelectedOptionalText(cmbPlayerClass),
                    ["overlay"] = overlayConfig.ToDictionary(),
                    ["window_width"] = (int)Math.Round(savedNormalWidth),
                    ["window_height"] = (int)Math.Round(savedNormalHeight),
                    ["window_maximized"] = savedIsMaximized
                };
                if (!string.IsNullOrWhiteSpace(savedReportEndpoint))
                {
                    data["report_endpoint"] = savedReportEndpoint;
                }
                string json = JsonSerializer.Serialize(data, new JsonSerializerOptions { WriteIndented = true });
                var temp = configPath + "." + Environment.ProcessId + ".tmp";
                try
                {
                    File.WriteAllText(temp, json, new UTF8Encoding(false));
                    File.Move(temp, configPath, overwrite: true);
                }
                finally { File.Delete(temp); }
            }
            catch { }
        }

        private bool EnsureEmbeddedPythonSiteEnabled(string pyWinDir)
        {
            try
            {
                string[] pthFiles = Directory.GetFiles(pyWinDir, "*._pth");
                if (pthFiles.Length == 0)
                    return true;

                foreach (string pthFile in pthFiles)
                {
                    string[] lines = File.ReadAllLines(pthFile);
                    bool hasActiveSite = false;
                    bool modified = false;

                    for (int i = 0; i < lines.Length; i++)
                    {
                        string trimmed = lines[i].Trim();
                        if (trimmed == "import site")
                        {
                            hasActiveSite = true;
                        }
                        else if (trimmed == "#import site")
                        {
                            lines[i] = "import site";
                            hasActiveSite = true;
                            modified = true;
                        }
                    }

                    if (modified)
                    {
                        File.WriteAllText(pthFile, string.Join(Environment.NewLine, lines) + Environment.NewLine, new UTF8Encoding(false));
                    }

                    if (!hasActiveSite)
                        return false;
                }

                return true;
            }
            catch
            {
                return false;
            }
        }

        private bool IsQwen3EnvironmentReady(string modelSize)
        {
            string engineDir = Path.Combine(baseDir, "engine", "audiocpp");
            if (!Directory.Exists(engineDir))
                return false;
            string serverExe = OperatingSystem.IsWindows() ? "audiocpp_server.exe" : "audiocpp_server";
            bool hasServer = File.Exists(Path.Combine(engineDir, serverExe))
                || Directory.GetFiles(engineDir, serverExe, SearchOption.AllDirectories).Length > 0;
            if (!hasServer)
                return false;

            string modelsDir = Path.Combine(baseDir, "models", "qwen3-tts");
            if (!Directory.Exists(modelsDir))
                return false;
            string needle = (modelSize ?? "0.6b").Contains("1.7") ? "1.7b" : "0.6b";
            bool hasGguf = false;
            foreach (string f in Directory.GetFiles(modelsDir, "*.gguf"))
            {
                if (Path.GetFileName(f).Contains(needle, StringComparison.OrdinalIgnoreCase)
                    && new FileInfo(f).Length > 100L * 1024 * 1024)
                {
                    hasGguf = true;
                    break;
                }
            }
            if (!hasGguf) return false;

            if (OperatingSystem.IsWindows())
            {
                string pyWinDir = Path.Combine(baseDir, "python", "win64");
                string sp = Path.Combine(pyWinDir, "Lib", "site-packages");
                bool pkgs = File.Exists(pythonExe)
                    && Directory.Exists(Path.Combine(sp, "numpy"))
                    && (File.Exists(Path.Combine(sp, "soundfile.py")) || Directory.Exists(Path.Combine(sp, "soundfile")));
                return pkgs && EnsureEmbeddedPythonSiteEnabled(pyWinDir);
            }
            else
            {
                string linPy = Path.Combine(baseDir, "python", "linux64", "bin", "python3");
                if (!File.Exists(linPy)) return false;
                string libDir = Path.Combine(baseDir, "python", "linux64", "lib");
                if (!Directory.Exists(libDir)) return false;
                foreach (var d in Directory.GetDirectories(libDir, "python3*"))
                {
                    string sp = Path.Combine(d, "site-packages");
                    if (Directory.Exists(Path.Combine(sp, "numpy"))
                        && (File.Exists(Path.Combine(sp, "soundfile.py")) || Directory.Exists(Path.Combine(sp, "soundfile"))))
                        return true;
                }
                return false;
            }
        }

        private bool IsPiper => cmbTtsEngine != null && GetSelectedCode(cmbTtsEngine, "omnivoice") == "piper";

        private bool IsPiperReady()
        {
            if (!File.Exists(pythonExe)) return false;
            string language = GetSelectedCode(cmbTtsLang, "de");
            string manifest = Path.Combine(baseDir, "data", "piper_voices.json");
            if (!File.Exists(manifest)) return false;
            try
            {
                using var doc = JsonDocument.Parse(File.ReadAllText(manifest));
                if (!doc.RootElement.TryGetProperty(language, out var spec)
                    || !spec.TryGetProperty("voice", out var voice) || !spec.TryGetProperty("size", out var size))
                    return false;
                string model = Path.Combine(baseDir, "models", "piper", voice.GetString() + ".onnx");
                if (!File.Exists(model) || new FileInfo(model).Length != size.GetInt64()
                    || !File.Exists(model + ".json")) return false;
            }
            catch (Exception ex) when (ex is IOException or JsonException or InvalidOperationException or FormatException)
            {
                return false;
            }

            static bool HasPackages(string dir) =>
                Directory.Exists(Path.Combine(dir, "piper_tts")) &&
                Directory.Exists(Path.Combine(dir, "rapidocr_onnxruntime")) &&
                Directory.Exists(Path.Combine(dir, "onnxruntime")) &&
                Directory.Exists(Path.Combine(dir, "scipy")) &&
                File.Exists(Path.Combine(dir, "soundfile.py")) &&
                File.Exists(Path.Combine(dir, "sounddevice.py"));

            if (OperatingSystem.IsWindows())
            {
                string win = Path.Combine(baseDir, "python", "win64");
                return HasPackages(Path.Combine(win, "Lib", "site-packages")) && EnsureEmbeddedPythonSiteEnabled(win);
            }
            string lib = Path.Combine(baseDir, "python", "linux64", "lib");
            return Directory.Exists(lib) && Array.Exists(Directory.GetDirectories(lib, "python3*"),
                d => HasPackages(Path.Combine(d, "site-packages")));
        }

        private bool IsAiEnvironmentReady()
        {
            string incompleteMarker = Path.Combine(baseDir, "python", ".setup_incomplete");
            if (File.Exists(incompleteMarker))
                return false;

            string activeEngine = cmbTtsEngine != null ? GetSelectedCode(cmbTtsEngine, "omnivoice") : "omnivoice";
            if (activeEngine == "piper") return IsPiperReady();
            if (activeEngine == "qwen3")
            {
                string qModel = cmbQwenModel != null ? GetSelectedCode(cmbQwenModel, "0.6b") : "0.6b";
                return IsQwen3EnvironmentReady(qModel);
            }

            if (OperatingSystem.IsWindows())
            {
                string pyWinDir = Path.Combine(baseDir, "python", "win64");
                string sitePackages = Path.Combine(pyWinDir, "Lib", "site-packages");
                bool packagesPresent = File.Exists(pythonExe)
                    && Directory.Exists(Path.Combine(sitePackages, "torch"))
                    && Directory.Exists(Path.Combine(sitePackages, "omnivoice"))
                    && Directory.Exists(Path.Combine(sitePackages, "numpy"))
                    && (File.Exists(Path.Combine(sitePackages, "soundfile.py")) || Directory.Exists(Path.Combine(sitePackages, "soundfile")));
                return packagesPresent && EnsureEmbeddedPythonSiteEnabled(pyWinDir);
            }
            else
            {
                string linPy = Path.Combine(baseDir, "python", "linux64", "bin", "python3");
                if (!File.Exists(linPy)) return false;
                string libDir = Path.Combine(baseDir, "python", "linux64", "lib");
                if (!Directory.Exists(libDir)) return false;
                foreach (var d in Directory.GetDirectories(libDir, "python3*"))
                {
                    string sp = Path.Combine(d, "site-packages");
                    if (Directory.Exists(Path.Combine(sp, "torch"))
                        && Directory.Exists(Path.Combine(sp, "omnivoice"))
                        && Directory.Exists(Path.Combine(sp, "numpy"))
                        && (File.Exists(Path.Combine(sp, "soundfile.py")) || Directory.Exists(Path.Combine(sp, "soundfile"))))
                        return true;
                }
                return false;
            }
        }

        private bool IsDatabaseReady()
        {
            string dbFile = Path.Combine(baseDir, "data", "lotro.db");
            if (!File.Exists(dbFile)) return false;
            return new FileInfo(dbFile).Length > 5 * 1024 * 1024;
        }

        private bool IsPluginInstalled()
        {
            try
            {
                string lotroDocs = LotroPathDetector.GetLotroDocumentsDir();
                string ttsDir = Path.Combine(lotroDocs, "Plugins", "TTS");
                return File.Exists(Path.Combine(ttsDir, "Main.lua"))
                    && (File.Exists(Path.Combine(ttsDir, "TTS.plugin")) || File.Exists(Path.Combine(lotroDocs, "Plugins", "TTS.plugin")));
            }
            catch
            {
                return false;
            }
        }

        private bool AreDatabaseSourcesNewer(string dbFile)
        {
            try
            {
                if (!File.Exists(dbFile)) return false;
                DateTime dbTime = File.GetLastWriteTimeUtc(dbFile);

                string srcDir = Path.Combine(baseDir, "src");
                if (Directory.Exists(srcDir))
                {
                    foreach (string f in Directory.GetFiles(srcDir, "*.xml", SearchOption.AllDirectories))
                    {
                        if (File.GetLastWriteTimeUtc(f) > dbTime) return true;
                    }
                    string npcDir = Path.Combine(srcDir, "npc");
                    if (Directory.Exists(npcDir))
                    {
                        foreach (string f in Directory.GetFiles(npcDir, "*.json", SearchOption.TopDirectoryOnly))
                        {
                            if (File.GetLastWriteTimeUtc(f) > dbTime) return true;
                        }
                    }
                }

                string voicesDir = Path.Combine(baseDir, "data", "voices");
                if (Directory.Exists(voicesDir))
                {
                    foreach (string f in Directory.GetFiles(voicesDir, "voice_index.json", SearchOption.AllDirectories))
                    {
                        if (File.GetLastWriteTimeUtc(f) > dbTime) return true;
                    }
                }
            }
            catch { }
            return false;
        }

        private static bool FilesDiffer(string file1, string file2)
        {
            try
            {
                var fi1 = new FileInfo(file1);
                var fi2 = new FileInfo(file2);
                if (fi1.Length != fi2.Length) return true;
                byte[] b1 = File.ReadAllBytes(file1);
                byte[] b2 = File.ReadAllBytes(file2);
                return !b1.AsSpan().SequenceEqual(b2);
            }
            catch
            {
                return true;
            }
        }

        private bool IsPluginUpdateAvailable()
        {
            try
            {
                if (!IsPluginInstalled()) return false;

                string lotroDocs = LotroPathDetector.GetLotroDocumentsDir();
                string installedDir = Path.Combine(lotroDocs, "Plugins", "TTS");
                string repoDir = Path.Combine(baseDir, "src", "plugins", "TTS");

                if (!Directory.Exists(repoDir) || !Directory.Exists(installedDir))
                    return false;

                foreach (string repoFile in Directory.GetFiles(repoDir))
                {
                    string fileName = Path.GetFileName(repoFile);
                    string installedFile = Path.Combine(installedDir, fileName);
                    if (!File.Exists(installedFile) || FilesDiffer(repoFile, installedFile))
                    {
                        return true;
                    }
                }
            }
            catch { }
            return false;
        }

        private static int ReadSqliteUserVersion(string dbFile)
        {
            try
            {
                using var fs = new FileStream(dbFile, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
                byte[] hdr = new byte[64];
                if (fs.Read(hdr, 0, 64) < 64) return -1;
                string magic = Encoding.ASCII.GetString(hdr, 0, 16);
                if (magic != "SQLite format 3\0") return -1;
                return (hdr[60] << 24) | (hdr[61] << 16) | (hdr[62] << 8) | hdr[63];
            }
            catch
            {
                return -1;
            }
        }

        private DatabaseStatusInfo QueryDatabaseStatus(string dbFile)
        {
            bool fileExists = File.Exists(dbFile);
            bool ready = IsDatabaseReady();
            int sizeMb = fileExists ? (int)(new FileInfo(dbFile).Length / (1024 * 1024)) : 0;
            int headerUserVersion = ready ? ReadSqliteUserVersion(dbFile) : -1;
            bool isLegacyHeader = ready && headerUserVersion == 0;
            bool schemaChanged = ready && headerUserVersion > 0 && headerUserVersion != RequiredQuestSchema;
            bool sourcesNewer = ready && AreDatabaseSourcesNewer(dbFile);

            string fallbackStatus = !ready ? "missing" : (isLegacyHeader ? "legacy" : (sourcesNewer ? "sources_updated" : "ready"));
            string fallbackBuilt = isLegacyHeader ? "Pre-v2.0-rc5" : "";
            string fallbackReason = !ready
                ? "Database file does not exist."
                : (isLegacyHeader
                    ? "Built before v2.0-rc5 (missing version metadata)."
                    : (sourcesNewer ? "Updated quest/NPC source files detected." : ""));

            var fallback = new DatabaseStatusInfo
            {
                Exists = fileExists,
                Ready = ready,
                SizeMb = sizeMb,
                Status = schemaChanged ? "schema_outdated" : fallbackStatus,
                NeedsRebuild = !ready || schemaChanged || isLegacyHeader,
                UpdateRecommended = !ready || schemaChanged || isLegacyHeader || sourcesNewer,
                SchemaVersion = headerUserVersion >= 0 ? headerUserVersion : null,
                BuiltAppVersion = fallbackBuilt,
                Reason = schemaChanged ? $"Quest database requires schema v{RequiredQuestSchema}." : fallbackReason
            };

            string genScript = Path.Combine(baseDir, "scripts", "generate_db.py");
            if (!File.Exists(pythonExe) || !File.Exists(genScript))
            {
                return fallback;
            }

            try
            {
                var psi = new ProcessStartInfo
                {
                    FileName = pythonExe,
                    Arguments = $"-u \"scripts/generate_db.py\" --check-status --json --app-version \"{AppVersion}\" --output \"{Path.TrimEndingDirectorySeparator(dbFile)}\"",
                    WorkingDirectory = baseDir,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    StandardOutputEncoding = Encoding.UTF8,
                    StandardErrorEncoding = Encoding.UTF8
                };
                psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
                psi.EnvironmentVariables["PYTHONUTF8"] = "1";

                using var p = Process.Start(psi);
                if (p == null) return fallback;

                string stdout = p.StandardOutput.ReadToEnd();
                if (!p.WaitForExit(5000))
                {
                    try { p.Kill(); } catch { }
                    return fallback;
                }
                if (p.ExitCode != 0 || string.IsNullOrWhiteSpace(stdout))
                {
                    return fallback;
                }

                string jsonLine = stdout.Trim();
                int lastNewline = jsonLine.LastIndexOf('\n');
                if (lastNewline >= 0) jsonLine = jsonLine.Substring(lastNewline + 1).Trim();

                using var doc = JsonDocument.Parse(jsonLine);
                var r = doc.RootElement;
                return new DatabaseStatusInfo
                {
                    Exists = r.TryGetProperty("exists", out var ex) && ex.ValueKind == JsonValueKind.True,
                    Ready = r.TryGetProperty("ready", out var rd) && rd.ValueKind == JsonValueKind.True,
                    Status = r.TryGetProperty("status", out var st) ? (st.GetString() ?? fallback.Status) : fallback.Status,
                    NeedsRebuild = r.TryGetProperty("needs_rebuild", out var nr) && nr.ValueKind == JsonValueKind.True,
                    UpdateRecommended = r.TryGetProperty("update_recommended", out var ur) && ur.ValueKind == JsonValueKind.True,
                    SizeMb = r.TryGetProperty("size_mb", out var sz) && sz.TryGetInt32(out int mb) ? mb : fallback.SizeMb,
                    SchemaVersion = r.TryGetProperty("schema_version", out var sv) && sv.TryGetInt32(out int sVer) ? sVer : null,
                    RequiredSchemaVersion = r.TryGetProperty("required_schema_version", out var rsv) && rsv.TryGetInt32(out int rVer) ? rVer : RequiredQuestSchema,
                    BuiltAppVersion = r.TryGetProperty("built_app_version", out var bv) ? (bv.GetString() ?? "") : "",
                    BuiltAtUtc = r.TryGetProperty("built_at_utc", out var ba) ? (ba.GetString() ?? "") : "",
                    Reason = r.TryGetProperty("reason", out var re) ? (re.GetString() ?? "") : ""
                };
            }
            catch
            {
                return fallback;
            }
        }

        private void ApplyDatabaseStatusToUi(DatabaseStatusInfo status, bool logNotice)
        {
            latestDbStatus = status;

            if (!status.Ready)
            {
                lblDbStatus.Text = "Missing (Auto-builds on Start)";
                lblDbStatus.Foreground = amberWarn;
                ToolTip.SetTip(lblDbStatus, "No complete data/lotro.db found yet. It builds automatically on start (~4s).");
                return;
            }

            string builtLabel = string.IsNullOrWhiteSpace(status.BuiltAppVersion) ? "unknown" : status.BuiltAppVersion;
            string builtAtNote = string.IsNullOrWhiteSpace(status.BuiltAtUtc) ? "" : $"\nBuilt at: {status.BuiltAtUtc}";

            if (status.Status == "schema_outdated")
            {
                lblDbStatus.Text = $"Rebuild Required ({builtLabel})";
                lblDbStatus.Foreground = redStop;
                ToolTip.SetTip(lblDbStatus, $"{status.Reason}\nDatabase schema mismatch — will auto-rebuild on Start or click 'Build Quest DB'.{builtAtNote}");
                if (logNotice)
                    AppendLog($"[WARNING] Quest database requires rebuild ({status.Reason}) -> Click 'Build Quest DB' or Start to rebuild for {AppVersion}.", redStop);
            }
            else if (status.Status == "legacy")
            {
                lblDbStatus.Text = $"Update Needed ({builtLabel})";
                lblDbStatus.Foreground = amberWarn;
                ToolTip.SetTip(lblDbStatus, $"{status.Reason}\nClick 'Build Quest DB' to rebuild with {AppVersion} version metadata (~4s).");
                if (logNotice)
                    AppendLog($"[NOTICE] Quest database has no version metadata ({builtLabel}). Click 'Build Quest DB' to update it to {AppVersion}.", amberWarn);
            }
            else if (status.Status == "sources_updated")
            {
                lblDbStatus.Text = $"Update Available ({builtLabel})";
                lblDbStatus.Foreground = amberWarn;
                ToolTip.SetTip(lblDbStatus, $"{status.Reason}\nBuilt with: {builtLabel} (Schema v{status.SchemaVersion ?? status.RequiredSchemaVersion}).{builtAtNote}\nClick 'Build Quest DB' to rebuild (~4s).");
                if (logNotice)
                    AppendLog($"[NOTICE] Quest database (built with {builtLabel}) is outdated: {status.Reason} Click 'Build Quest DB' to update.", amberWarn);
            }
            else if (remoteDataUpdates.Count > 0)
            {
                string itemsDesc = string.Join(", ", remoteDataUpdates);
                lblDbStatus.Text = "Data Update Available";
                lblDbStatus.Foreground = amberWarn;
                ToolTip.SetTip(lblDbStatus, $"Built with: {builtLabel} (Schema v{status.SchemaVersion ?? status.RequiredSchemaVersion}){builtAtNote}\nOnline data updates available: {itemsDesc}\nClick 'Update Data & DB' to download only changed JSON/XML files and rebuild lotro.db.");
            }
            else
            {
                lblDbStatus.Text = $"Ready ({status.SizeMb} MB | {builtLabel})";
                lblDbStatus.Foreground = greenOk;
                ToolTip.SetTip(lblDbStatus, $"Built with: {builtLabel} (Schema v{status.SchemaVersion ?? status.RequiredSchemaVersion}){builtAtNote}\nAll source files match.");
            }
        }

        private async Task RunRemoteDataCheckAsync(bool silent)
        {
            // The release ZIP omits quest XMLs. First setup synchronizes them together
            // with the bundled NPC and metadata files before building the database.
            if (!IsDatabaseReady()) return;
            int revision = dataRevision;
            try
            {
                var updates = await UpdateChecker.CheckRemoteDataUpdatesAsync(baseDir);
                await Dispatcher.UIThread.InvokeAsync(() =>
                {
                    if (revision != dataRevision) return;
                    remoteDataUpdates = updates;
                    if (latestDbStatus != null)
                    {
                        ApplyDatabaseStatusToUi(latestDbStatus, logNotice: false);
                    }
                    if (updates.Count > 0)
                    {
                        string itemsDesc = string.Join(", ", updates);
                        AppendLog($"[NOTICE] Online quest/NPC data update available ({itemsDesc}). Click 'Update Data & DB' to download only changed files and rebuild lotro.db.", amberWarn);
                    }
                    else if (!silent)
                    {
                        AppendLog("[OK] Quest & NPC data sources are up to date.", greenOk);
                    }
                });
            }
            catch { }
        }

        private void RefreshSystemStatus() => RefreshSystemStatus(checkDbAsync: true);

        private void RefreshSystemStatus(bool checkDbAsync)
        {
            Dispatcher.UIThread.Post(() =>
            {
                string activeEngine = cmbTtsEngine != null ? GetSelectedCode(cmbTtsEngine, "omnivoice") : "omnivoice";
                string qModel = cmbQwenModel != null ? GetSelectedCode(cmbQwenModel, "0.6b") : "0.6b";
                if (IsAiEnvironmentReady())
                {
                    string hw = "CPU";
                    if (activeEngine == "piper") hw = "Piper (CPU)";
                    else if (activeEngine == "qwen3")
                    {
                        string engineDir = Path.Combine(baseDir, "engine", "audiocpp");
                        if (Directory.Exists(engineDir))
                        {
                            var files = Directory.GetFiles(engineDir, "*", SearchOption.AllDirectories);
                            bool hasCuda = Array.Exists(files, f =>
                            {
                                string n = Path.GetFileName(f).ToLowerInvariant();
                                return n.Contains("ggml-cuda") || n.Contains("cudart");
                            });
                            bool hasVulkan = Array.Exists(files, f =>
                                Path.GetFileName(f).ToLowerInvariant().Contains("ggml-vulkan"));
                            if (hasCuda) hw = $"Qwen3 {qModel.ToUpperInvariant()} (CUDA)";
                            else if (hasVulkan) hw = $"Qwen3 {qModel.ToUpperInvariant()} (Vulkan)";
                            else hw = $"Qwen3 {qModel.ToUpperInvariant()} (CPU)";
                        }
                    }
                    else
                    {
                        if (OperatingSystem.IsWindows())
                        {
                            string torchLib = Path.Combine(baseDir, "python", "win64", "Lib", "site-packages", "torch", "lib");
                            if (File.Exists(Path.Combine(torchLib, "amdhip64.dll")) || File.Exists(Path.Combine(torchLib, "torch_hip.dll")))
                                hw = "OmniVoice (AMD ROCm)";
                            else if (File.Exists(Path.Combine(torchLib, "torch_cuda.dll")))
                                hw = "OmniVoice (NVIDIA CUDA)";
                            else
                                hw = "OmniVoice (CPU)";
                        }
                        else
                        {
                            string linLib = Path.Combine(baseDir, "python", "linux64", "lib");
                            hw = "OmniVoice (CPU)";
                            if (Directory.Exists(linLib))
                            {
                                foreach (var pydir in Directory.GetDirectories(linLib, "python3*"))
                                {
                                    string tLib = Path.Combine(pydir, "site-packages", "torch", "lib");
                                    if (Directory.Exists(tLib))
                                    {
                                        if (File.Exists(Path.Combine(tLib, "libtorch_hip.so"))) hw = "OmniVoice (AMD ROCm)";
                                        else if (File.Exists(Path.Combine(tLib, "libtorch_cuda.so"))) hw = "OmniVoice (NVIDIA CUDA)";
                                    }
                                }
                            }
                        }
                    }

                    bool hasFfmpeg = IsPiper || IsFfmpegAvailable();
                    if (hasFfmpeg)
                    {
                        lblEnvStatus.Text = $"Ready ({hw})";
                        lblEnvStatus.Foreground = greenOk;
                    }
                    else
                    {
                        lblEnvStatus.Text = $"FFmpeg Missing ({hw} — Click Setup TTS)";
                        lblEnvStatus.Foreground = amberWarn;
                    }
                }
                else
                {
                    string incompleteMarker = Path.Combine(baseDir, "python", ".setup_incomplete");
                    string engName = IsPiper ? "Piper " + GetSelectedCode(cmbTtsLang, "de").ToUpperInvariant() : activeEngine == "qwen3" ? $"Qwen3 {qModel.ToUpperInvariant()}" : "OmniVoice";
                    if (IsPiper && GetSelectedCode(cmbTtsLang, "de") is "it" or "nl")
                    {
                        lblEnvStatus.Text = "Piper requires DE, EN, FR or ES";
                        lblEnvStatus.Foreground = amberWarn;
                    }
                    else if (File.Exists(incompleteMarker))
                    {
                        lblEnvStatus.Text = "Incomplete / Failed (Click Setup TTS)";
                        lblEnvStatus.Foreground = redStop;
                    }
                    else
                    {
                        lblEnvStatus.Text = $"{engName} Not Installed (Click Setup TTS)";
                        lblEnvStatus.Foreground = amberWarn;
                    }
                }

                string dbFile = Path.Combine(baseDir, "data", "lotro.db");
                if (IsDatabaseReady())
                {
                    long mb = new FileInfo(dbFile).Length / (1024 * 1024);
                    if (latestDbStatus != null && latestDbStatus.Ready)
                    {
                        ApplyDatabaseStatusToUi(latestDbStatus, logNotice: false);
                    }
                    else
                    {
                        lblDbStatus.Text = $"Ready ({mb} MB | Checking...)";
                        lblDbStatus.Foreground = greenOk;
                    }

                    if (checkDbAsync)
                    {
                        int revision = dataRevision;
                        _ = Task.Run(() =>
                        {
                            var dbStatus = QueryDatabaseStatus(dbFile);
                            Dispatcher.UIThread.Post(() =>
                            {
                                if (revision == dataRevision)
                                    ApplyDatabaseStatusToUi(dbStatus, logNotice: false);
                            });
                        });
                    }
                }
                else
                {
                    latestDbStatus = null;
                    lblDbStatus.Text = "Missing (Auto-builds on Start)";
                    lblDbStatus.Foreground = amberWarn;
                }

                if (IsPluginInstalled())
                {
                    if (IsPluginUpdateAvailable())
                    {
                        lblPluginStatus.Text = "Update Available (Click Install)";
                        lblPluginStatus.Foreground = amberWarn;
                    }
                    else
                    {
                        lblPluginStatus.Text = "Installed in LOTRO";
                        lblPluginStatus.Foreground = greenOk;
                    }
                }
                else
                {
                    lblPluginStatus.Text = "Not Installed (Click Install)";
                    lblPluginStatus.Foreground = amberWarn;
                }
            });
        }

        private void SetButtonsEnabled(bool enabled)
        {
            Dispatcher.UIThread.Post(() =>
            {
                btnSetupAi.IsEnabled = enabled;
                btnRebuildDb.IsEnabled = enabled;
                btnUpdateSources.IsEnabled = enabled;
                btnInstallPlugin.IsEnabled = enabled;
                btnTestSpeech.IsEnabled = enabled;
                if (btnPreGenZone != null) btnPreGenZone.IsEnabled = !isTaskRunning;
                cmbClientLang.IsEnabled = enabled;
                cmbTtsLang.IsEnabled = enabled;
                cmbComputeMode.IsEnabled = enabled;
                if (cmbTtsEngine != null) cmbTtsEngine.IsEnabled = enabled;
                if (cmbQwenModel != null) cmbQwenModel.IsEnabled = enabled;
                chkMiddleMouse.IsEnabled = enabled;
                chkNarratorMode.IsEnabled = enabled && !IsPiper;
                cmbNarratorVoice.IsEnabled = enabled && !IsPiper && (chkNarratorMode.IsChecked ?? false);
                UpdateServiceActionButtons();
            });
        }

        private void InstallLuaPluginSilent()
        {
            try
            {
                string srcDir = Path.Combine(baseDir, "src", "plugins", "TTS");
                if (!Directory.Exists(srcDir))
                {
                    AppendLog($"[ERROR] Plugin source folder not found: {srcDir}", redStop);
                    return;
                }
                string lotroDocs = LotroPathDetector.GetLotroDocumentsDir();
                string pluginsRoot = Path.Combine(lotroDocs, "Plugins");
                string targetTtsDir = Path.Combine(pluginsRoot, "TTS");
                Directory.CreateDirectory(targetTtsDir);

                foreach (string file in Directory.GetFiles(srcDir))
                {
                    string dest = Path.Combine(targetTtsDir, Path.GetFileName(file));
                    File.Copy(file, dest, true);
                }

                // Clean up any legacy duplicate TTS.plugin directly under Plugins/
                string legacyPluginDescriptor = Path.Combine(pluginsRoot, "TTS.plugin");
                if (File.Exists(legacyPluginDescriptor))
                {
                    try { File.Delete(legacyPluginDescriptor); } catch { }
                }

                // Repair any TTS_WindowPos.plugindata files corrupted by DE/FR Turbine.PluginData.Save decimal commas
                SanitizeLegacyPluginDataFiles(lotroDocs);

                AppendLog($"[OK] LOTRO Lua Plugin installed to: {targetTtsDir}", greenOk);
                RefreshSystemStatus();
            }
            catch (Exception ex)
            {
                AppendLog($"[ERROR] Could not install LOTRO Lua Plugin: {ex.Message}", redStop);
            }
        }

        private void SanitizeLegacyPluginDataFiles(string lotroDocs)
        {
            try
            {
                string pluginDataDir = Path.Combine(lotroDocs, "PluginData");
                if (!Directory.Exists(pluginDataDir)) return;

                foreach (string file in Directory.EnumerateFiles(pluginDataDir, "TTS_WindowPos.plugindata", SearchOption.AllDirectories))
                {
                    try
                    {
                        string raw = File.ReadAllText(file, Encoding.UTF8);
                        bool hasCommaNumbers = Regex.IsMatch(raw, @"\[\s*-?\d+,\d+\s*\]") || Regex.IsMatch(raw, @"=\s*-?\d+,\d+");
                        bool hasUnquotedNumbers = Regex.IsMatch(raw, @"\[\""(?:left|top|width)\""\]\s*=\s*-?\d");
                        if (!hasCommaNumbers && !hasUnquotedNumbers) continue;

                        var mLeft = Regex.Match(raw, @"\[\""left\""\]\s*=\s*\""?(-?\d+)");
                        var mTop = Regex.Match(raw, @"\[\""top\""\]\s*=\s*\""?(-?\d+)");
                        var mWidth = Regex.Match(raw, @"\[\""width\""\]\s*=\s*\""?(-?\d+)");
                        var mGender = Regex.Match(raw, @"\[\""gender\""\]\s*=\s*\""([MF])\""");

                        if (mLeft.Success || mTop.Success || mWidth.Success)
                        {
                            var lines = new List<string>();
                            if (mLeft.Success) lines.Add($"\t[\"left\"] = \"{mLeft.Groups[1].Value}\"");
                            if (mTop.Success) lines.Add($"\t[\"top\"] = \"{mTop.Groups[1].Value}\"");
                            if (mWidth.Success) lines.Add($"\t[\"width\"] = \"{mWidth.Groups[1].Value}\"");
                            if (mGender.Success) lines.Add($"\t[\"gender\"] = \"{mGender.Groups[1].Value}\"");

                            string repaired = "return\n{\n" + string.Join(",\n", lines) + "\n}\n";
                            File.WriteAllText(file, repaired, new UTF8Encoding(false));
                            AppendLog($"[FIX] Repaired legacy TTS_WindowPos.plugindata: {file}", amberWarn);
                        }
                        else
                        {
                            File.Delete(file);
                            AppendLog($"[FIX] Removed corrupted TTS_WindowPos.plugindata: {file}", amberWarn);
                        }
                    }
                    catch { }
                }
            }
            catch { }
        }

        private enum PreStartAction
        {
            Cancel,
            UpdateAndStart,
            StartAnyway
        }

        private async Task<PreStartAction> ShowPreStartBumperAsync(List<string> issues, bool canStartAnyway)
        {
            var result = PreStartAction.Cancel;

            var dlg = new Window
            {
                Title = "LOTRO-TTS — Components Need Attention",
                Width = 540,
                MinWidth = 460,
                MaxWidth = 620,
                SizeToContent = SizeToContent.Height,
                WindowStartupLocation = WindowStartupLocation.CenterOwner,
                Background = bgDark,
                CanResize = false
            };

            try
            {
                using var iconStream = Avalonia.Platform.AssetLoader.Open(new Uri("avares://LOTRO-TTS/lotro_tts.ico"));
                dlg.Icon = new WindowIcon(iconStream);
            }
            catch { }

            var root = new Grid
            {
                Margin = new Thickness(24, 20, 24, 20),
                RowDefinitions = new RowDefinitions("Auto,Auto,Auto,Auto")
            };

            var header = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                Spacing = 10,
                Margin = new Thickness(0, 0, 0, 10)
            };
            header.Children.Add(new TextBlock
            {
                Text = "⚠",
                FontSize = 22,
                FontWeight = FontWeight.Bold,
                Foreground = amberWarn,
                VerticalAlignment = VerticalAlignment.Center
            });
            header.Children.Add(new TextBlock
            {
                Text = canStartAnyway ? "Updates Recommended Before Starting" : "Setup / Rebuild Required",
                FontSize = 17,
                FontWeight = FontWeight.Bold,
                Foreground = amberWarn,
                VerticalAlignment = VerticalAlignment.Center
            });
            Grid.SetRow(header, 0);
            root.Children.Add(header);

            var intro = new TextBlock
            {
                Text = canStartAnyway
                    ? "One or more LOTRO-TTS components are missing or outdated:"
                    : "The following required components must be installed or rebuilt before starting:",
                FontSize = 13,
                Foreground = textLight,
                TextWrapping = TextWrapping.Wrap,
                Margin = new Thickness(0, 0, 0, 10)
            };
            Grid.SetRow(intro, 1);
            root.Children.Add(intro);

            var listBorder = new Border
            {
                Background = bgCard,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(6),
                Padding = new Thickness(12, 10),
                Margin = new Thickness(0, 0, 0, 18)
            };
            var listStack = new StackPanel { Spacing = 6 };
            foreach (string issue in issues)
            {
                listStack.Children.Add(new TextBlock
                {
                    Text = $"• {issue}",
                    FontSize = 12.5,
                    Foreground = textLight,
                    TextWrapping = TextWrapping.Wrap,
                    LineHeight = 18
                });
            }
            listBorder.Child = listStack;
            Grid.SetRow(listBorder, 2);
            root.Children.Add(listBorder);

            var buttons = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                HorizontalAlignment = HorizontalAlignment.Right,
                Spacing = 10
            };

            var btnCancel = new Button
            {
                Content = "Cancel",
                Background = bgCard,
                Foreground = textMuted,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                Padding = new Thickness(14, 7),
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            btnCancel.Click += (s, e) => { result = PreStartAction.Cancel; dlg.Close(); };
            buttons.Children.Add(btnCancel);

            if (canStartAnyway)
            {
                var btnSkip = new Button
                {
                    Content = "Start Anyway",
                    Background = bgCard,
                    Foreground = textLight,
                    BorderBrush = borderBrush,
                    BorderThickness = new Thickness(1),
                    Padding = new Thickness(14, 7),
                    Cursor = new Cursor(StandardCursorType.Hand)
                };
                btnSkip.Click += (s, e) => { result = PreStartAction.StartAnyway; dlg.Close(); };
                buttons.Children.Add(btnSkip);
            }

            var btnUpdate = new Button
            {
                Content = canStartAnyway ? "Update & Start" : "Setup / Fix & Start",
                Background = goldAccent,
                Foreground = new SolidColorBrush(Color.FromRgb(20, 22, 28)),
                FontWeight = FontWeight.Bold,
                Padding = new Thickness(16, 7),
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            btnUpdate.Click += (s, e) => { result = PreStartAction.UpdateAndStart; dlg.Close(); };
            buttons.Children.Add(btnUpdate);

            Grid.SetRow(buttons, 3);
            root.Children.Add(buttons);

            dlg.Content = root;
            await dlg.ShowDialog(this);
            return result;
        }

        private async void OnStartStopClicked(object? sender, Avalonia.Interactivity.RoutedEventArgs e)
        {
            if (isServiceRunning)
            {
                StopActiveProcess();
                return;
            }

            if (isTaskRunning)
            {
                AppendLog("[NOTICE] A task is currently running. Please wait for it to finish.", amberWarn);
                return;
            }

            SaveConfig();

            bool aiReady = IsAiEnvironmentReady();
            bool ffmpegReady = aiReady && (IsPiper || IsFfmpegAvailable());
            bool pluginInstalled = IsPluginInstalled();
            bool pluginOutdated = pluginInstalled && IsPluginUpdateAvailable();

            string dbFile = Path.Combine(baseDir, "data", "lotro.db");
            var currentDbStatus = await Task.Run(() => QueryDatabaseStatus(dbFile));
            ApplyDatabaseStatusToUi(currentDbStatus, logNotice: false);

            bool dbMissingOrBroken = !IsDatabaseReady() || currentDbStatus.NeedsRebuild;
            bool dbOutdated = !dbMissingOrBroken && currentDbStatus.UpdateRecommended;
            bool hasRemoteDataUpdates = remoteDataUpdates.Count > 0;

            bool needsSetup = !aiReady || !ffmpegReady;
            bool needsDb = dbMissingOrBroken || dbOutdated || hasRemoteDataUpdates;
            bool needsPlugin = !pluginInstalled || pluginOutdated;

            // Migrate on Start when no other installation or download needs a decision.
            if (!needsSetup && !needsPlugin && !hasRemoteDataUpdates && currentDbStatus.NeedsRebuild
                && currentDbStatus.SchemaVersion is >= 0 and < RequiredQuestSchema)
            {
                AppendLog("Upgrading the quest database to include all quest givers...", goldAccent);
                RunSequentialTasksAndStartService(null, null, null, true);
                return;
            }

            if (needsSetup || needsDb || needsPlugin)
            {
                var issues = new List<string>();
                if (!aiReady)
                {
                    string incompleteMarker = Path.Combine(baseDir, "python", ".setup_incomplete");
                    issues.Add(File.Exists(incompleteMarker)
                        ? "TTS Environment: Previous setup was incomplete or failed."
                        : "TTS Environment: Not installed yet.");
                }
                else if (!ffmpegReady)
                {
                    issues.Add("TTS Environment: Portable FFmpeg is missing (re-running Setup TTS will install it).");
                }

                if (dbMissingOrBroken)
                {
                    string dbReason = !string.IsNullOrWhiteSpace(currentDbStatus.Reason)
                        ? currentDbStatus.Reason
                        : "Quest database is missing or requires a rebuild.";
                    issues.Add($"Quest Database: {dbReason}");
                }
                else if (dbOutdated)
                {
                    string builtLabel = string.IsNullOrWhiteSpace(currentDbStatus.BuiltAppVersion)
                        ? "older version"
                        : currentDbStatus.BuiltAppVersion;
                    string dbReason = !string.IsNullOrWhiteSpace(currentDbStatus.Reason)
                        ? currentDbStatus.Reason
                        : $"Built with {builtLabel} — newer quest/NPC data is available.";
                    issues.Add($"Quest Database: Outdated ({dbReason})");
                }

                if (hasRemoteDataUpdates)
                {
                    issues.Add($"Online Data Sources: Updates available ({string.Join(", ", remoteDataUpdates)}) — downloads only changed JSON/XML files & rebuilds DB.");
                }

                if (!pluginInstalled)
                {
                    issues.Add("LOTRO Lua Plugin: Not installed yet.");
                }
                else if (pluginOutdated)
                {
                    issues.Add("LOTRO Lua Plugin: Update available (if LOTRO is already running, reload via /plugins refresh, /zusatzmodule aktualisieren, or /extensions rafraîchir).");
                }

                bool canStartAnyway = aiReady && !dbMissingOrBroken && File.Exists(pythonExe);
                var choice = await ShowPreStartBumperAsync(issues, canStartAnyway);
                if (choice == PreStartAction.Cancel)
                    return;

                if (choice == PreStartAction.UpdateAndStart)
                {
                    if (needsPlugin)
                    {
                        InstallLuaPluginSilent();
                        if (pluginOutdated)
                        {
                            AppendLog("[NOTICE] LOTRO Plugin updated — if LOTRO is already running, run /plugins refresh (EN), /zusatzmodule aktualisieren (DE), or /extensions rafraîchir (FR).", amberWarn);
                        }
                    }

                    if (needsSetup)
                    {
                        string curEng = GetSelectedCode(cmbTtsEngine, "omnivoice");
                        string curMod = GetSelectedCode(cmbQwenModel, "0.6b");
                        var dlg = new SetupAiDialog(curEng, curMod, GetSelectedCode(cmbTtsLang, "de"));
                        await dlg.ShowDialog(this);
                        if (string.IsNullOrEmpty(dlg.SelectedMode)) return;

                        SelectByPrefix(cmbTtsEngine, dlg.SelectedEngine);
                        SelectByPrefix(cmbQwenModel, dlg.SelectedModel);
                        bool isQwenSel = dlg.SelectedEngine == "qwen3";
                        if (pnlQwenModel != null) pnlQwenModel.IsVisible = isQwenSel;
                        UpdateComputeModeItems(isQwenSel);
                        SaveConfig();

                        RunSequentialTasksAndStartService(dlg.SelectedEngine, dlg.SelectedModel, dlg.SelectedMode, needsDb, updateSources: hasRemoteDataUpdates);
                        return;
                    }

                    if (!File.Exists(pythonExe))
                    {
                        AppendLog($"[ERROR] Python was not found at: {pythonExe}", redStop);
                        return;
                    }

                    if (needsDb)
                    {
                        RunSequentialTasksAndStartService(null, null, null, true, updateSources: hasRemoteDataUpdates);
                        return;
                    }
                }
            }

            if (!File.Exists(pythonExe))
            {
                AppendLog($"[ERROR] Python was not found at: {pythonExe}", redStop);
                return;
            }

            StartTtsServiceProcess();
        }

        private void OnDataSynchronized()
        {
            // Ignore checks started against the previous files, even if they finish later.
            dataRevision++;
            remoteDataUpdates.Clear();
            latestDbStatus = null;
        }

        private int RunDatabaseSetup(bool updateSources)
        {
            bool sync = updateSources || !IsDatabaseReady();
            AppendLog(sync ? "\n>>> Updating data and building the quest database" :
                             "\n>>> Building the quest database from local files", goldAccent);
            int code = RunPythonBlocking(sync ? UpdateDataArgs :
                $"-u \"scripts/generate_db.py\" --app-version \"{AppVersion}\"");
            if (sync && code == 0)
                Dispatcher.UIThread.Post(OnDataSynchronized);
            return code;
        }

        private void RunSequentialTasksAndStartService(string? setupEngine, string? setupModel, string? setupMode, bool buildDb, bool updateSources = false)
        {
            string setupLang = GetSelectedCode(cmbTtsLang, "de");
            isTaskRunning = true;
            SetButtonsEnabled(false);
            btnStartStop.IsEnabled = false;

            ThreadPool.QueueUserWorkItem(_ =>
            {
                try
                {
                    if (OperatingSystem.IsLinux() && !File.Exists(pythonExe))
                    {
                        bool ok = EnsureLinuxPythonAvailable();
                        if (!ok)
                        {
                            Dispatcher.UIThread.Post(() =>
                            {
                                isTaskRunning = false;
                                SetButtonsEnabled(true);
                                btnStartStop.IsEnabled = true;
                            });
                            return;
                        }
                    }

                    if (!string.IsNullOrEmpty(setupMode))
                    {
                        string eng = string.IsNullOrEmpty(setupEngine) ? "omnivoice" : setupEngine;
                        string mod = string.IsNullOrEmpty(setupModel) ? "0.6b" : setupModel;
                        string label = eng == "piper" ? $"Piper / CPU / {setupLang.ToUpperInvariant()}" : eng == "qwen3" ? $"QWEN3 {mod.ToUpperInvariant()} / {setupMode.ToUpperInvariant()}" : $"OMNIVOICE / {setupMode.ToUpperInvariant()}";
                        AppendLog($"\n>>> Running First-Time TTS Environment Setup ({label})...", goldAccent);
                        int code = RunPythonBlocking($"-u \"scripts/setup_tts.py\" --engine {eng} --model {mod} --mode {setupMode}" + (eng == "piper" ? $" --lang {setupLang}" : ""));
                        RefreshSystemStatus();
                        if (code != 0)
                        {
                            AppendLog($"[ERROR] TTS Environment Setup exited with code {code}", redStop);
                            return;
                        }
                    }

                    if (updateSources || buildDb || !IsDatabaseReady())
                    {
                        int code = RunDatabaseSetup(updateSources);
                        RefreshSystemStatus();
                        if (code != 0)
                        {
                            AppendLog($"[ERROR] Database generation exited with code {code}", redStop);
                            return;
                        }
                    }

                    Dispatcher.UIThread.Post(() =>
                    {
                        isTaskRunning = false;
                        btnStartStop.IsEnabled = true;
                        StartTtsServiceProcess();
                    });
                }
                finally
                {
                    Dispatcher.UIThread.Post(() =>
                    {
                        isTaskRunning = false;
                        btnStartStop.IsEnabled = true;
                        if (!isServiceRunning) SetButtonsEnabled(true);
                    });
                }
            });
        }

        private int RunPythonBlocking(string arguments)
        {
            try
            {
                var psi = new ProcessStartInfo
                {
                    FileName = pythonExe,
                    Arguments = arguments,
                    WorkingDirectory = baseDir,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    StandardOutputEncoding = Encoding.UTF8,
                    StandardErrorEncoding = Encoding.UTF8
                };
                psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
                psi.EnvironmentVariables["PYTHONUTF8"] = "1";
                psi.EnvironmentVariables["HF_HUB_VERBOSITY"] = "error";
                psi.EnvironmentVariables["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1";

                using var p = new Process { StartInfo = psi };
                p.OutputDataReceived += (s, ev) =>
                {
                    if (ev.Data == null) return;
                    if (HandleServiceControlLine(ev.Data)) return;
                    AppendLog(ev.Data);
                };
                p.ErrorDataReceived += (s, ev) =>
                {
                    if (ev.Data == null) return;
                    if (HandleServiceControlLine(ev.Data)) return;
                    AppendLog(ev.Data);
                };
                p.Start();
                p.BeginOutputReadLine();
                p.BeginErrorReadLine();
                p.WaitForExit();
                return p.ExitCode;
            }
            catch (Exception ex)
            {
                AppendLog($"[ERROR] {ex.Message}", redStop);
                return -1;
            }
        }

        private bool EnsureLinuxPythonAvailable()
        {
            if (!OperatingSystem.IsLinux()) return true;

            string linuxPyDir = Path.Combine(baseDir, "python", "linux64");
            string linuxPyExe = Path.Combine(linuxPyDir, "bin", "python3");

            if (File.Exists(linuxPyExe))
            {
                pythonExe = linuxPyExe;
                return true;
            }

            AppendLog("\n========================================================", goldAccent);
            AppendLog(">>> Standalone Python for Linux not found.", goldAccent);
            AppendLog(">>> Downloading portable Python 3.13 from python-build-standalone...", goldAccent);
            AppendLog("========================================================", goldAccent);

            string downloadUrl = "https://github.com/astral-sh/python-build-standalone/releases/download/20241016/cpython-3.13.0+20241016-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz";
            string tempTar = Path.Combine(baseDir, "python", "linux64_python.tar.gz");

            try
            {
                Directory.CreateDirectory(Path.Combine(baseDir, "python"));
                if (Directory.Exists(linuxPyDir))
                {
                    try { Directory.Delete(linuxPyDir, true); } catch { }
                }
                Directory.CreateDirectory(linuxPyDir);

                using (var client = new HttpClient())
                {
                    client.DefaultRequestHeaders.Add("User-Agent", "LOTRO-TTS-Installer");
                    using var response = client.GetAsync(downloadUrl, HttpCompletionOption.ResponseHeadersRead).GetAwaiter().GetResult();
                    response.EnsureSuccessStatusCode();

                    long? totalBytes = response.Content.Headers.ContentLength;
                    using var inStream = response.Content.ReadAsStream();
                    using var outStream = new FileStream(tempTar, FileMode.Create, FileAccess.Write, FileShare.None);

                    byte[] buffer = new byte[128 * 1024];
                    long downloaded = 0;
                    long lastReport = 0;
                    int bytesRead;

                    while ((bytesRead = inStream.Read(buffer, 0, buffer.Length)) > 0)
                    {
                        outStream.Write(buffer, 0, bytesRead);
                        downloaded += bytesRead;
                        if (downloaded - lastReport >= 5 * 1024 * 1024 || (totalBytes.HasValue && downloaded == totalBytes.Value))
                        {
                            lastReport = downloaded;
                            double mb = downloaded / (1024.0 * 1024.0);
                            if (totalBytes.HasValue)
                            {
                                double totalMb = totalBytes.Value / (1024.0 * 1024.0);
                                AppendLog($"  Downloading: {mb:F1} MB / {totalMb:F1} MB ({(int)(downloaded * 100 / totalBytes.Value)}%)...");
                            }
                            else
                            {
                                AppendLog($"  Downloading: {mb:F1} MB...");
                            }
                        }
                    }
                }

                AppendLog(">>> Extracting portable Python to python/linux64...", goldAccent);

                bool tarSuccess = false;
                try
                {
                    var psi = new ProcessStartInfo
                    {
                        FileName = "tar",
                        Arguments = $"-xzf \"{tempTar}\" -C \"{linuxPyDir}\" --strip-components=1",
                        UseShellExecute = false,
                        CreateNoWindow = true
                    };
                    using var p = Process.Start(psi);
                    p?.WaitForExit();
                    tarSuccess = (p?.ExitCode == 0);
                }
                catch { }

                if (!tarSuccess || !File.Exists(linuxPyExe))
                {
                    using var fs = File.OpenRead(tempTar);
                    using var gz = new GZipStream(fs, CompressionMode.Decompress);
                    using var reader = new TarReader(gz);

                    while (reader.GetNextEntry() is { } entry)
                    {
                        string rel = entry.Name;
                        int slash = rel.IndexOf('/');
                        if (slash >= 0) rel = rel.Substring(slash + 1);
                        if (string.IsNullOrEmpty(rel)) continue;

                        string dest = Path.Combine(linuxPyDir, rel);
                        if (entry.EntryType == TarEntryType.Directory)
                        {
                            Directory.CreateDirectory(dest);
                        }
                        else if (entry.EntryType is TarEntryType.RegularFile or TarEntryType.V7RegularFile)
                        {
                            Directory.CreateDirectory(Path.GetDirectoryName(dest)!);
                            entry.ExtractToFile(dest, overwrite: true);
                        }
                        else if (entry.EntryType == TarEntryType.SymbolicLink)
                        {
                            Directory.CreateDirectory(Path.GetDirectoryName(dest)!);
                            if (File.Exists(dest) || Directory.Exists(dest)) File.Delete(dest);
                            File.CreateSymbolicLink(dest, entry.LinkName);
                        }
                    }
                }

                try { File.Delete(tempTar); } catch { }

                try
                {
                    File.SetUnixFileMode(linuxPyExe, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute |
                                                     UnixFileMode.GroupRead | UnixFileMode.GroupExecute |
                                                     UnixFileMode.OtherRead | UnixFileMode.OtherExecute);
                }
                catch
                {
                    try
                    {
                        using var cp = Process.Start(new ProcessStartInfo("chmod", $"+x \"{linuxPyExe}\"") { UseShellExecute = false, CreateNoWindow = true });
                        cp?.WaitForExit(2000);
                    }
                    catch { }
                }

                if (File.Exists(linuxPyExe))
                {
                    pythonExe = linuxPyExe;
                    AppendLog("[OK] Portable Python successfully installed to python/linux64!", greenOk);
                    Dispatcher.UIThread.Post(RefreshSystemStatus);
                    return true;
                }
                else
                {
                    AppendLog($"[ERROR] Failed to extract Python to {linuxPyExe}", redStop);
                    return false;
                }
            }
            catch (Exception ex)
            {
                AppendLog($"[ERROR] Failed to download portable Python: {ex.Message}", redStop);
                try { if (File.Exists(tempTar)) File.Delete(tempTar); } catch { }
                return false;
            }
        }

        private void HandleAudioDuckSignal(bool shouldDuck)
        {
            lock (duckStateLock)
            {
                try { unduckDelayCts?.Cancel(); unduckDelayCts?.Dispose(); } catch { }
                unduckDelayCts = null;

                if (shouldDuck)
                {
                    if (!audioDuckingEnabled) return;
                    int duckPct = currentDuckVolume;
                    ThreadPool.QueueUserWorkItem(_ => ProcessVolumeManager.ApplyLotroDuckVolume(duckPct));
                }
                else
                {
                    var cts = new CancellationTokenSource();
                    unduckDelayCts = cts;
                    var token = cts.Token;
                    _ = Task.Run(async () =>
                    {
                        try
                        {
                            await Task.Delay(250, token);
                            if (!token.IsCancellationRequested)
                            {
                                ProcessVolumeManager.RestoreLotroDuckVolume();
                            }
                        }
                        catch (OperationCanceledException) { }
                        finally
                        {
                            lock (duckStateLock)
                            {
                                if (ReferenceEquals(unduckDelayCts, cts))
                                    unduckDelayCts = null;
                            }
                            cts.Dispose();
                        }
                    });
                }
            }
        }

        private void RestoreAudioDuckImmediate()
        {
            lock (duckStateLock)
            {
                try { unduckDelayCts?.Cancel(); unduckDelayCts?.Dispose(); } catch { }
                unduckDelayCts = null;
            }
            ProcessVolumeManager.RestoreLotroDuckVolume();
        }

        private bool HandleServiceControlLine(string line)
        {
            string trimmed = line.Trim();
            if (trimmed == "[AUDIO_DUCK:1]")
            {
                HandleAudioDuckSignal(true);
                return true;
            }
            if (trimmed == "[AUDIO_DUCK:0]")
            {
                HandleAudioDuckSignal(false);
                return true;
            }
            if (trimmed.StartsWith("[SCAN_START]") || trimmed.StartsWith("[SCAN_READY]"))
            {
                var id = trimmed[(trimmed.IndexOf(']') + 1)..];
                Dispatcher.UIThread.Post(() =>
                {
                    if (trimmed.StartsWith("[SCAN_START]"))
                    {
                        currentScanId = id;
                        previewReady = false;
                    }
                    else if (currentScanId == id) previewReady = true;
                });
                return true;
            }
            const string voiceMetaPrefix = "[VOICE_META]";
            if (trimmed.StartsWith(voiceMetaPrefix, StringComparison.Ordinal))
            {
                string payload = trimmed.Substring(voiceMetaPrefix.Length).Trim();
                if (VoiceReportContext.TryParseJson(payload, out var ctx) && ctx != null)
                {
                    Dispatcher.UIThread.Post(() =>
                    {
                        lastVoiceReportContext = ctx;
                        if (lblLastVoiceHint != null)
                        {
                            string langTag = string.IsNullOrWhiteSpace(ctx.TtsLang) ? "" : $"{ctx.TtsLang.ToUpperInvariant()} / ";
                            string npcTag = string.IsNullOrWhiteSpace(ctx.NpcName) ? "" : $" ({ctx.NpcName})";
                            lblLastVoiceHint.Text = $"Last voice: {langTag}{ctx.VoiceId}{npcTag}";
                            lblLastVoiceHint.Foreground = textMuted;
                        }
                    });
                }
                return true;
            }
            const string overlayPrefix = "[OVERLAY]";
            if (trimmed.StartsWith(overlayPrefix, StringComparison.Ordinal))
            {
                string payload = trimmed.Substring(overlayPrefix.Length).Trim();
                try
                {
                    using var doc = JsonDocument.Parse(payload);
                    var clone = doc.RootElement.Clone();
                    Dispatcher.UIThread.Post(() =>
                    {
                        try
                        {
                            string evType = clone.TryGetProperty("type", out var tp) && tp.ValueKind == JsonValueKind.String ? (tp.GetString() ?? "") : "";
                            bool isSettingsAction = evType == "action"
                                && clone.TryGetProperty("action", out var ap)
                                && ap.ValueKind == JsonValueKind.String
                                && ap.GetString() == "toggle_settings";
                            if (!overlayConfig.Enabled && !isSettingsAction && (overlayWindow == null || !overlayWindow.IsSettingsOpen))
                                return;
                            EnsureOverlayWindow().HandleJsonEvent(clone);
                        }
                        catch { }
                    });
                }
                catch { }
                return true;
            }
            const string zonePrefix = "[CURRENT_ZONE]";
            if (trimmed.StartsWith(zonePrefix, StringComparison.Ordinal))
            {
                string payload = trimmed.Substring(zonePrefix.Length).Trim();
                try
                {
                    using var doc = JsonDocument.Parse(payload);
                    var r = doc.RootElement;
                    int? cid = r.TryGetProperty("category_id", out var cp) && cp.ValueKind == JsonValueKind.Number && cp.TryGetInt32(out int cv) ? cv : null;
                    string zname = r.TryGetProperty("zone_name", out var zp) && zp.ValueKind == JsonValueKind.String ? (zp.GetString() ?? "") : "";
                    int total = r.TryGetProperty("total", out var totp) && totp.ValueKind == JsonValueKind.Number && totp.TryGetInt32(out int tv) ? tv : 0;
                    Dispatcher.UIThread.Post(() =>
                    {
                        currentZoneCategoryId = cid;
                        currentZoneName = zname;
                        if (lblZonePreGenStatus != null && !string.IsNullOrWhiteSpace(zname))
                        {
                            lblZonePreGenStatus.Text = total > 0 ? $"Zone: {zname} ({total})" : $"Zone: {zname}";
                            lblZonePreGenStatus.Foreground = textMuted;
                            ToolTip.SetTip(lblZonePreGenStatus, $"Current detected quest zone: {zname} ({total} dialogues in lotro.db)");
                        }
                    });
                }
                catch { }
                return true;
            }
            const string pregenPrefix = "[PREGEN_STATUS]";
            if (trimmed.StartsWith(pregenPrefix, StringComparison.Ordinal))
            {
                string payload = trimmed.Substring(pregenPrefix.Length).Trim();
                try
                {
                    using var doc = JsonDocument.Parse(payload);
                    var r = doc.RootElement;
                    string state = r.TryGetProperty("state", out var sp) && sp.ValueKind == JsonValueKind.String ? (sp.GetString() ?? "") : "";
                    string zname = r.TryGetProperty("zone_name", out var zp) && zp.ValueKind == JsonValueKind.String ? (zp.GetString() ?? "") : "";
                    int cached = r.TryGetProperty("cached", out var ccp) && ccp.ValueKind == JsonValueKind.Number && ccp.TryGetInt32(out int ccv) ? ccv : 0;
                    int total = r.TryGetProperty("total", out var totp) && totp.ValueKind == JsonValueKind.Number && totp.TryGetInt32(out int tv) ? tv : 0;
                    Dispatcher.UIThread.Post(() =>
                    {
                        if (lblZonePreGenStatus == null) return;
                        if (state == "done")
                        {
                            lblZonePreGenStatus.Text = $"Zone: {zname} ✓ ({total})";
                            lblZonePreGenStatus.Foreground = greenOk;
                        }
                        else if (state == "running")
                        {
                            lblZonePreGenStatus.Text = $"Pre-Gen: {zname} ({cached}/{total})";
                            lblZonePreGenStatus.Foreground = goldAccent;
                        }
                        else if (state == "paused")
                        {
                            lblZonePreGenStatus.Text = $"Zone: {zname} ({cached}/{total})";
                            lblZonePreGenStatus.Foreground = textMuted;
                        }
                    });
                }
                catch { }
                return true;
            }
            const string playerPrefix = "[PLAYER_INFO]";
            if (trimmed.StartsWith(playerPrefix, StringComparison.Ordinal))
            {
                string payload = trimmed.Substring(playerPrefix.Length).Trim();
                try
                {
                    using var doc = JsonDocument.Parse(payload);
                    var r = doc.RootElement;
                    string pname = r.TryGetProperty("name", out var np) ? np.GetString() ?? "" : "";
                    if (!string.IsNullOrWhiteSpace(pname))
                    {
                        var prof = new PreGenPlayerProfile
                        {
                            Name = pname,
                            Race = r.TryGetProperty("race", out var rp) ? rp.GetString() ?? "" : "",
                            Gender = r.TryGetProperty("gender", out var gp) ? gp.GetString() ?? "M" : "M",
                            PlayerClass = r.TryGetProperty("player_class", out var clp) ? clp.GetString() ?? "" : "",
                        };
                        Dispatcher.UIThread.Post(() => detectedPlayerProfile = prof);
                    }
                }
                catch { }
                return true;
            }
            return false;
        }

        private OverlayWindow EnsureOverlayWindow()
        {
            if (overlayWindow == null)
            {
                overlayWindow = new OverlayWindow(baseDir, overlayConfig, () =>
                {
                    if (cmbOverlayLayout != null)
                    {
                        bool prevLoading = isLoadingConfig;
                        isLoadingConfig = true;
                        try { SelectByPrefix(cmbOverlayLayout, overlayConfig.LayoutMode); }
                        finally { isLoadingConfig = prevLoading; }
                    }
                    SaveConfig();
                });
            }
            return overlayWindow;
        }

        private async void OnPreGenZoneClicked(object? sender, Avalonia.Interactivity.RoutedEventArgs e)
        {
            if (isTaskRunning) return;
            if (!IsDatabaseReady())
            {
                AppendLog("[WARNING] Quest database (data/lotro.db) is missing. Click 'Build Quest DB' first.", amberWarn);
                return;
            }
            if (OperatingSystem.IsWindows())
                EnsureEmbeddedPythonSiteEnabled(Path.Combine(baseDir, "python", "win64"));

            if (IsPiper && !IsPiperReady())
            {
                AppendLog("[NOTICE] Run Setup TTS for the selected Piper language (DE, EN, FR or ES) first.", amberWarn);
                return;
            }

            var fallbackProf = GetFallbackPlayerProfile();
            var effectivePlayer = (detectedPlayerProfile != null && !string.IsNullOrWhiteSpace(detectedPlayerProfile.Name))
                ? detectedPlayerProfile
                : fallbackProf;

            var opts = new PreGenDialogOptions
            {
                BaseDir = baseDir,
                PythonExe = pythonExe,
                TtsLang = GetSelectedCode(cmbTtsLang, "de"),
                TtsEngine = GetSelectedCode(cmbTtsEngine, "omnivoice"),
                QwenModel = GetSelectedCode(cmbQwenModel, "0.6b"),
                ComputeMode = GetSelectedCode(cmbComputeMode, "auto"),
                Speed = Math.Clamp((int)(Math.Round(sliderSpeed.Value / 5.0) * 5), 75, 135),
                ParagraphPauseMs = paragraphPauseMs,
                NarratorMode = !IsPiper && chkNarratorMode?.IsChecked == true,
                NarratorVoice = GetSelectedVoiceId(cmbNarratorVoice, savedNarratorVoice),
                CurrentZoneCategoryId = currentZoneCategoryId,
                CurrentZoneName = currentZoneName,
                DetectedPlayer = effectivePlayer,
                IsLiveServiceRunning = isServiceRunning,
            };

            var dlg = new PreGenDialog(opts);
            await dlg.ShowDialog(this);
        }

        private static void SelectExactOrFirst(ComboBox? cmb, string value)
        {
            if (cmb == null || cmb.ItemsSource == null) return;
            if (string.IsNullOrWhiteSpace(value)) { cmb.SelectedIndex = 0; return; }
            int idx = 0;
            foreach (var item in cmb.ItemsSource)
            {
                if (item is string s && string.Equals(s, value, StringComparison.OrdinalIgnoreCase))
                {
                    cmb.SelectedIndex = idx;
                    return;
                }
                idx++;
            }
            cmb.SelectedIndex = 0;
        }

        private static string GetSelectedOptionalText(ComboBox? cmb)
        {
            if (cmb == null || cmb.SelectedIndex <= 0) return "";
            return (cmb.SelectedItem as string)?.Trim() ?? "";
        }

        private static string GetSelectedGenderCode(ComboBox? cmb)
        {
            if (cmb == null || cmb.SelectedIndex <= 0) return "";
            return cmb.SelectedIndex == 2 ? "F" : "M";
        }

        private PreGenPlayerProfile? GetFallbackPlayerProfile()
        {
            string name = (txtPlayerName?.Text ?? "").Trim();
            string race = GetSelectedOptionalText(cmbPlayerRace);
            string gender = GetSelectedGenderCode(cmbPlayerGender);
            string pclass = GetSelectedOptionalText(cmbPlayerClass);
            if (string.IsNullOrWhiteSpace(name) && string.IsNullOrWhiteSpace(race) && string.IsNullOrWhiteSpace(pclass))
                return null;
            return new PreGenPlayerProfile
            {
                Name = name,
                Race = race,
                Gender = gender,
                PlayerClass = pclass,
            };
        }

        private async void OnReportIssueClicked(object? sender, Avalonia.Interactivity.RoutedEventArgs e)
        {
            string dbVerLabel = latestDbStatus != null && !string.IsNullOrWhiteSpace(latestDbStatus.BuiltAppVersion)
                ? latestDbStatus.BuiltAppVersion
                : (IsDatabaseReady() ? "unknown" : "missing");

            string logExcerpt;
            lock (logHistoryLock)
            {
                int skip = Math.Max(0, recentLogLines.Count - 40);
                var slice = new List<string>();
                for (int i = skip; i < recentLogLines.Count; i++)
                    slice.Add(recentLogLines[i]);
                logExcerpt = string.Join("\n", slice);
            }

            var hostMeta = new ReportHostMetadata
            {
                AppVersion = AppVersion,
                DbVersion = dbVerLabel,
                OsInfo = ReportHostMetadata.DetectOsSummary(),
                ComputeMode = GetSelectedCode(cmbComputeMode, "auto"),
                ClientLang = GetSelectedCode(cmbClientLang, "de"),
                TtsLang = GetSelectedCode(cmbTtsLang, "de"),
                NarratorMode = !IsPiper && chkNarratorMode?.IsChecked == true,
                ReportEndpointOverride = savedReportEndpoint,
                RecentLogExcerpt = logExcerpt,
                LastScanScreenshotPath = previewReady ? Path.Combine(baseDir, "cache", "last_scan.jpg") : ""
            };

            var dlg = new ReportDialog(lastVoiceReportContext?.ScanId == currentScanId ? lastVoiceReportContext : null, hostMeta);
            await dlg.ShowDialog(this);
            if (!string.IsNullOrWhiteSpace(dlg.SubmittedIssueUrl))
            {
                AppendLog($"[REPORT] GitHub Issue #{dlg.SubmittedIssueNumber} submitted: {dlg.SubmittedIssueUrl}", greenOk);
            }
        }

        private bool IsFfmpegAvailable()
        {
            string exeName = OperatingSystem.IsWindows() ? "ffmpeg.exe" : "ffmpeg";
            string pySubdir = OperatingSystem.IsWindows() ? "win64" : "linux64";
            string pyDir = Path.Combine(baseDir, "python", pySubdir);

            if (File.Exists(Path.Combine(pyDir, "Scripts", exeName)) ||
                File.Exists(Path.Combine(pyDir, "bin", exeName)) ||
                File.Exists(Path.Combine(pyDir, exeName)))
            {
                return true;
            }

            string? pathEnv = Environment.GetEnvironmentVariable("PATH");
            if (!string.IsNullOrWhiteSpace(pathEnv))
            {
                foreach (string dir in pathEnv.Split(Path.PathSeparator, StringSplitOptions.RemoveEmptyEntries))
                {
                    try
                    {
                        if (File.Exists(Path.Combine(dir.Trim(), exeName)))
                            return true;
                    }
                    catch { }
                }
            }
            return false;
        }

        private void SendServiceIpcCommand(string command)
        {
            if (!isServiceRunning || activeProcess == null || activeProcess.HasExited) return;
            try
            {
                lock (stdinLock)
                {
                    activeProcess.StandardInput.WriteLine(command);
                    activeProcess.StandardInput.Flush();
                }
            }
            catch (Exception ex)
            {
                AppendLog($"[ERROR] Could not send '{command}' command: {ex.Message}", redStop);
            }
        }

        private void OnReplayLastClicked(object? sender, Avalonia.Interactivity.RoutedEventArgs e) => SendServiceIpcCommand("REPLAY");

        private void OnSkipNextClicked(object? sender, Avalonia.Interactivity.RoutedEventArgs e) => SendServiceIpcCommand("SKIP");

        private void StartTtsServiceProcess()
        {
            string clientLang = GetSelectedCode(cmbClientLang, "de");
            string ttsLang = GetSelectedCode(cmbTtsLang, "de");
            string mode = GetSelectedCode(cmbComputeMode, "auto");
            string ttsEngine = GetSelectedCode(cmbTtsEngine, "omnivoice");
            string qwenModel = GetSelectedCode(cmbQwenModel, "0.6b");
            int volume = (int)sliderVolume.Value;
            int speed = Math.Clamp((int)(Math.Round(sliderSpeed.Value / 5.0) * 5), 75, 135);
            bool useMouse = chkMiddleMouse.IsChecked ?? true;
            bool qMode = chkQueueMode?.IsChecked ?? false;
            string replayArg = string.IsNullOrWhiteSpace(replayHotkey) ? "none" : replayHotkey;
            string skipArg = string.IsNullOrWhiteSpace(skipHotkey) ? "none" : skipHotkey;

            bool narratorMode = !IsPiper && chkNarratorMode.IsChecked == true;
            string narratorVoice = GetSelectedVoiceId(cmbNarratorVoice, savedNarratorVoice);

            string engineArgs = ttsEngine == "qwen3"
                ? $" --tts-engine qwen3 --qwen-model {qwenModel}"
                : $" --tts-engine {ttsEngine}";

            string args = $"-u \"scripts/lotro_service.py\" --client-lang {clientLang} --tts-lang {ttsLang} --mode {mode}{engineArgs} --volume {volume} --speed {speed} --paragraph-pause-ms {paragraphPauseMs} --stop-hotkey {stopHotkey} --replay-hotkey {replayArg} --skip-hotkey {skipArg} --emit-duck-events --gui-ipc" +
                          (qMode ? " --queue-mode" : "") +
                          (idlePreGenEnabled ? " --idle-pregen" : "") +
                          (narratorMode ? $" --narrator-mode --narrator-voice {narratorVoice}" : "") +
                          (useMouse ? "" : " --no-mouse");

            // Watch the same documents folder the plugin is installed into (the service's own
            // detection may pick a different folder, e.g. ~/Documents instead of the Proton prefix).
            // Trailing separator trimmed so a final '\' cannot escape the closing quote on Windows.
            string lotroDocsDir = Path.TrimEndingDirectorySeparator(LotroPathDetector.GetLotroDocumentsDir());
            args += $" --docs-dir \"{lotroDocsDir}\"";

            string engineLabel = IsPiper ? "Piper" : ttsEngine == "qwen3" ? $"Qwen3 {qwenModel.ToUpperInvariant()}" : "OmniVoice";
            AppendLog("\n======================================================================", goldAccent);
            AppendLog($"Starting LOTRO-TTS Service [Engine: {engineLabel} | Client: {clientLang.ToUpperInvariant()} | TTS: {ttsLang.ToUpperInvariant()} | Mode: {mode.ToUpperInvariant()} | Vol: {volume}% | Speed: {speed}%]...", goldAccent);
            string stopHint = (!qMode && useMouse) ? $"[{stopHotkey.ToUpperInvariant()}] or [MOUSE 3]" : $"[{stopHotkey.ToUpperInvariant()}]";
            string replayHint = !string.IsNullOrWhiteSpace(replayHotkey) && replayHotkey is not ("none" or "off" or "disabled")
                ? $" | Replay: [{replayHotkey.ToUpperInvariant()}]"
                : "";
            string skipHint = (qMode && !string.IsNullOrWhiteSpace(skipHotkey) && skipHotkey is not ("none" or "off" or "disabled"))
                ? $" | Skip: [{skipHotkey.ToUpperInvariant()}]"
                : "";
            string duckHint = audioDuckingEnabled ? $"{currentDuckVolume}%" : "OFF";
            string overlayHint = overlayConfig.Enabled ? $"ON ({OverlayConfig.StyleDisplayLabel(overlayConfig.SubtitleStyle)})" : "OFF";
            string idleHint = idlePreGenEnabled ? "ON" : "OFF";
            AppendLog($"[HOTKEY] Stop: {stopHint}{replayHint}{skipHint} | Queue: {(qMode ? "ON" : "OFF")} | Ducking: {duckHint} | Overlay: {overlayHint} | Idle Pre-Gen: {idleHint}", goldAccent);
            if (narratorMode)
            {
                AppendLog($"[NARRATOR MODE] Active — all dialogue will be read using single narrator voice: '{narratorVoice}'", goldAccent);
            }
            AppendLog("======================================================================", goldAccent);

            try
            {
                var psi = new ProcessStartInfo
                {
                    FileName = pythonExe,
                    Arguments = args,
                    WorkingDirectory = baseDir,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    RedirectStandardInput = true,
                    RedirectStandardOutput = true,
                    RedirectStandardError = true,
                    StandardOutputEncoding = Encoding.UTF8,
                    StandardErrorEncoding = Encoding.UTF8
                };
                psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8";
                psi.EnvironmentVariables["PYTHONUTF8"] = "1";
                psi.EnvironmentVariables["HF_HUB_VERBOSITY"] = "error";
                psi.EnvironmentVariables["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1";

                string? missingModuleLine = null;
                activeProcess = new Process { StartInfo = psi, EnableRaisingEvents = true };
                activeProcess.OutputDataReceived += (s, ev) =>
                {
                    if (ev.Data == null) return;
                    if (HandleServiceControlLine(ev.Data)) return;
                    if (missingModuleLine == null && ev.Data.Contains("ModuleNotFoundError:", StringComparison.Ordinal))
                        missingModuleLine = ev.Data.Trim();
                    AppendLog(ev.Data);
                };
                activeProcess.ErrorDataReceived += (s, ev) =>
                {
                    if (ev.Data == null) return;
                    if (HandleServiceControlLine(ev.Data)) return;
                    if (missingModuleLine == null && ev.Data.Contains("ModuleNotFoundError:", StringComparison.Ordinal))
                        missingModuleLine = ev.Data.Trim();
                    AppendLog(ev.Data);
                };
                activeProcess.Exited += (s, ev) =>
                {
                    RestoreAudioDuckImmediate();
                    string? detectedMissing = missingModuleLine;
                    Dispatcher.UIThread.Post(async () =>
                    {
                        isServiceRunning = false;
                        btnStartStop.Content = "START LOTRO-TTS";
                        btnStartStop.Background = greenOk;
                        SetButtonsEnabled(true);
                        if (overlayWindow != null)
                        {
                            overlayWindow.ClearNowPlaying();
                            overlayWindow.SetQueueItems(new List<OverlayQueueItem>());
                        }
                        AppendLog("[Service Stopped]", amberWarn);

                        if (!string.IsNullOrEmpty(detectedMissing))
                        {
                            AppendLog("[HINT] Missing Python package detected! Please click 'Setup TTS (GPU/CPU)' to repair your environment (even if the status card shows 'Ready').", amberWarn);
                            RefreshSystemStatus(checkDbAsync: false);
                            try
                            {
                                var dlg = new MessageDialog(
                                    "LOTRO-TTS — Setup Repair Required",
                                    "Missing Python Dependency",
                                    $"The TTS service stopped because a required Python package could not be loaded:\n\n{detectedMissing}\n\nPlease click 'Setup TTS (GPU/CPU)' to re-run the setup and repair your Python environment — even if the TTS Environment status currently shows 'Ready'.",
                                    MessageDialogType.Warning
                                );
                                await dlg.ShowDialog(this);
                            }
                            catch { }
                        }
                    });
                };

                currentScanId = "";
                previewReady = false;
                activeProcess.Start();
                activeProcess.BeginOutputReadLine();
                activeProcess.BeginErrorReadLine();

                isServiceRunning = true;
                btnStartStop.Content = "STOP LOTRO-TTS";
                btnStartStop.Background = redStop;
                SetButtonsEnabled(false);
            }
            catch (Exception ex)
            {
                RestoreAudioDuckImmediate();
                AppendLog($"[ERROR] Failed to start service: {ex.Message}", redStop);
            }
        }

        private void StopActiveProcess()
        {
            try
            {
                RestoreAudioDuckImmediate();
                if (activeProcess != null && !activeProcess.HasExited)
                {
                    AppendLog("Stopping LOTRO-TTS Service cleanly...", amberWarn);

                    // 1. Request graceful shutdown via GUI IPC so listeners, Qwen3 server, and cache writers finish cleanly
                    try
                    {
                        lock (stdinLock)
                        {
                            activeProcess.StandardInput.WriteLine("QUIT");
                            activeProcess.StandardInput.Flush();
                        }
                        if (activeProcess.WaitForExit(1800))
                            return;
                    }
                    catch { }

                    // 2. Fallback: terminate process tree if graceful shutdown timed out
                    if (!activeProcess.HasExited)
                    {
                        if (OperatingSystem.IsWindows())
                        {
                            try
                            {
                                var killPsi = new ProcessStartInfo
                                {
                                    FileName = "taskkill",
                                    Arguments = $"/PID {activeProcess.Id} /T /F",
                                    CreateNoWindow = true,
                                    UseShellExecute = false
                                };
                                using var kp = Process.Start(killPsi);
                                kp?.WaitForExit(3000);
                            }
                            catch { activeProcess.Kill(); }
                        }
                        else
                        {
                            try
                            {
                                activeProcess.Kill(entireProcessTree: true);
                            }
                            catch { activeProcess.Kill(); }
                        }
                    }
                }
            }
            catch { }
        }

        private void RunBackgroundToolTask(string title, string pythonArgs, Action? onSuccess = null)
        {
            if (isServiceRunning || isTaskRunning) return;
            isTaskRunning = true;
            SetButtonsEnabled(false);
            btnStartStop.IsEnabled = false;

            AppendLog($"\n>>> {title}...", goldAccent);
            ThreadPool.QueueUserWorkItem(_ =>
            {
                if (OperatingSystem.IsLinux() && !File.Exists(pythonExe))
                {
                    bool ok = EnsureLinuxPythonAvailable();
                    if (!ok)
                    {
                        Dispatcher.UIThread.Post(() =>
                        {
                            isTaskRunning = false;
                            SetButtonsEnabled(true);
                            btnStartStop.IsEnabled = true;
                        });
                        return;
                    }
                }

                int code = RunPythonBlocking(pythonArgs);
                Dispatcher.UIThread.Post(() =>
                {
                    if (code == 0)
                    {
                        onSuccess?.Invoke();
                        AppendLog($"[OK] {title} completed successfully!", greenOk);
                    }
                    else
                    {
                        AppendLog($"[ERROR] {title} exited with code {code}", redStop);
                    }

                    RefreshSystemStatus();
                    isTaskRunning = false;
                    SetButtonsEnabled(true);
                    btnStartStop.IsEnabled = true;
                });
            });
        }

        private async void OnSetupAiClicked(object? sender, Avalonia.Interactivity.RoutedEventArgs e)
        {
            if (isServiceRunning || isTaskRunning) return;

            string curEng = GetSelectedCode(cmbTtsEngine, "omnivoice");
            string curMod = GetSelectedCode(cmbQwenModel, "0.6b");
            var dlg = new SetupAiDialog(curEng, curMod, GetSelectedCode(cmbTtsLang, "de"));
            await dlg.ShowDialog(this);
            if (string.IsNullOrEmpty(dlg.SelectedMode)) return;
            string eng = dlg.SelectedEngine;
            string mod = dlg.SelectedModel;
            string mode = dlg.SelectedMode;
            string setupLang = GetSelectedCode(cmbTtsLang, "de");

            SelectByPrefix(cmbTtsEngine, eng);
            SelectByPrefix(cmbQwenModel, mod);
            bool isQwenSetup = eng == "qwen3";
            if (pnlQwenModel != null) pnlQwenModel.IsVisible = isQwenSetup;
            UpdateComputeModeItems(isQwenSetup);
            SaveConfig();

            if (!IsPluginInstalled() || IsPluginUpdateAvailable())
            {
                InstallLuaPluginSilent();
            }

            isTaskRunning = true;
            SetButtonsEnabled(false);
            btnStartStop.IsEnabled = false;

            string label = eng == "piper" ? $"Piper / CPU / {setupLang.ToUpperInvariant()}" : eng == "qwen3" ? $"QWEN3 {mod.ToUpperInvariant()} / {mode.ToUpperInvariant()}" : $"OMNIVOICE / {mode.ToUpperInvariant()}";
            AppendLog($"\n>>> TTS Environment Setup ({label})...", goldAccent);
            ThreadPool.QueueUserWorkItem(_ =>
            {
                if (OperatingSystem.IsLinux() && !File.Exists(pythonExe))
                {
                    bool ok = EnsureLinuxPythonAvailable();
                    if (!ok)
                    {
                        Dispatcher.UIThread.Post(() =>
                        {
                            isTaskRunning = false;
                            SetButtonsEnabled(true);
                            btnStartStop.IsEnabled = true;
                        });
                        return;
                    }
                }

                int code = RunPythonBlocking($"-u \"scripts/setup_tts.py\" --engine {eng} --model {mod} --mode {mode}" + (eng == "piper" ? $" --lang {setupLang}" : ""));
                if (code == 0 && !IsDatabaseReady())
                    code = RunDatabaseSetup(updateSources: true);
                Dispatcher.UIThread.Post(() =>
                {
                    if (code == 0)
                        AppendLog("[OK] TTS Engine & Database Setup completed successfully!", greenOk);
                    else
                        AppendLog($"[ERROR] Setup exited with code {code}", redStop);

                    RefreshSystemStatus();
                    isTaskRunning = false;
                    SetButtonsEnabled(true);
                    btnStartStop.IsEnabled = true;
                });
            });
        }

        private void OnRebuildDbClicked(object? sender, Avalonia.Interactivity.RoutedEventArgs e)
        {
            RunBackgroundToolTask("Generating SQLite Quest Database (data/lotro.db)", $"-u \"scripts/generate_db.py\" --app-version \"{AppVersion}\"");
        }

        private void OnUpdateSourcesClicked(object? sender, Avalonia.Interactivity.RoutedEventArgs e)
        {
            RunBackgroundToolTask(
                "Updating Quest & NPC Data Sources + Rebuilding DB",
                UpdateDataArgs,
                onSuccess: OnDataSynchronized
            );
        }

        private void OnInstallPluginClicked(object? sender, Avalonia.Interactivity.RoutedEventArgs e)
        {
            InstallLuaPluginSilent();
        }

        private void OnTestSpeechClicked(object? sender, Avalonia.Interactivity.RoutedEventArgs e)
        {
            if (!IsAiEnvironmentReady())
            {
                AppendLog("[ERROR] TTS AI Environment is not set up yet. Please click 'Setup TTS (GPU/CPU)' first.", redStop);
                return;
            }

            SaveConfig();
            string ttsLang = GetSelectedCode(cmbTtsLang, "de");
            string mode = GetSelectedCode(cmbComputeMode, "auto");
            string ttsEngine = GetSelectedCode(cmbTtsEngine, "omnivoice");
            string qwenModel = GetSelectedCode(cmbQwenModel, "0.6b");
            int volume = (int)sliderVolume.Value;
            int speed = Math.Clamp((int)(Math.Round(sliderSpeed.Value / 5.0) * 5), 75, 135);
            string sampleText = "Die Welt ist im Wandel. Ich spüre es im Wasser, ich spüre es in der Erde.";
            if (ttsLang == "en") sampleText = "The world is changed. I feel it in the water, I feel it in the earth.";
            else if (ttsLang == "fr") sampleText = "Le monde a changé. Je le sens dans l'eau, je le sens dans la terre.";
            else if (ttsLang == "es") sampleText = "El mundo ha cambiado. Lo siento en el agua, lo siento en la tierra.";
            else if (ttsLang == "it") sampleText = "Il mondo è cambiato. Lo sento nell'acqua, lo sento nella terra.";
            else if (ttsLang == "nl") sampleText = "De wereld is veranderd. Ik voel het in het water, ik voel het in de aarde.";

            string engineArgs = ttsEngine == "qwen3"
                ? $" --tts-engine qwen3 --qwen-model {qwenModel}"
                : $" --tts-engine {ttsEngine}";
            string engLabel = IsPiper ? "Piper" : ttsEngine == "qwen3" ? $"Qwen3:{qwenModel.ToUpperInvariant()}" : "OmniVoice";

            string args = $"-u \"scripts/tts_speaker.py\" --npc \"Galadriel\" --lang {ttsLang} --device {mode}{engineArgs} --volume {volume} --speed {speed} --emit-voice-meta --text \"{sampleText}\"";
            RunBackgroundToolTask($"Testing {engLabel} Voice Output (Galadriel / {ttsLang.ToUpperInvariant()} / Mode: {mode.ToUpperInvariant()} / Vol: {volume}% / Speed: {speed}%)", args);
        }

        private void UpdateComputeModeItems(bool isQwen, string? preferredCode = null)
        {
            if (cmbComputeMode == null) return;
            string currentCode = preferredCode ?? GetSelectedCode(cmbComputeMode, "auto");
            if (!isQwen && currentCode == "vulkan")
            {
                currentCode = "auto";
            }

            if (IsPiper) currentCode = "cpu";
            string[] items = IsPiper ? new[] { "cpu — CPU Only" } : isQwen
                ? new[]
                {
                    "auto — Auto (GPU / Vulkan / Low-End / CPU)",
                    "cuda — GPU (NVIDIA CUDA)",
                    "low-gpu — Low-End GPU (<= 6 GB)",
                    "vulkan — Vulkan GPU (AMD / Intel)",
                    "cpu — CPU Only"
                }
                : new[]
                {
                    "auto — Auto (GPU / Low-End / CPU)",
                    "cuda — GPU (NVIDIA / AMD ROCm)",
                    "low-gpu — Low-End GPU (<= 6 GB)",
                    "cpu — CPU Only"
                };

            bool prevLoading = isLoadingConfig;
            isLoadingConfig = true;
            try
            {
                cmbComputeMode.ItemsSource = items;
                SelectByPrefix(cmbComputeMode, currentCode);
            }
            finally
            {
                isLoadingConfig = prevLoading;
            }
        }

        private async Task ShowQwen3NoticeDialogAsync()
        {
            var dlg = new Window
            {
                Title = $"LOTRO-TTS {AppVersion} — New TTS Engine Option",
                Width = 560,
                Height = 320,
                CanResize = false,
                WindowStartupLocation = WindowStartupLocation.CenterOwner,
                Background = bgDark
            };
            try
            {
                using var iconStream = Avalonia.Platform.AssetLoader.Open(new Uri("avares://LOTRO-TTS/lotro_tts.ico"));
                dlg.Icon = new WindowIcon(iconStream);
            }
            catch { }

            var grid = new Grid
            {
                Margin = new Thickness(20),
                RowDefinitions = new RowDefinitions("Auto,*,Auto")
            };

            var lblTitle = new TextBlock
            {
                Text = "Choose a voice engine for your PC",
                FontSize = 15,
                FontWeight = FontWeight.Bold,
                Foreground = goldAccent,
                TextWrapping = TextWrapping.Wrap,
                Margin = new Thickness(0, 0, 0, 12)
            };
            Grid.SetRow(lblTitle, 0);
            grid.Children.Add(lblTitle);

            var bodyCard = new Border
            {
                Background = bgCard,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(6),
                Padding = new Thickness(14)
            };
            var lblBody = new TextBlock
            {
                Text =
                    "OmniVoice remains the default engine for the highest voice quality (including its Low-End GPU mode).\n\n" +
                    "Qwen3-TTS offers voice cloning with lower memory use. Try it on:\n" +
                    "  • Low-End GPUs (<= 6 GB VRAM)\n" +
                    "  • AMD Radeon (RX 5000–9000) & Intel Arc / integrated graphics (Vulkan)\n" +
                    "\nCPU cloning may take minutes per sentence. For older CPUs try Piper, a single narrator without cloning (DE, EN, FR, ES).\n\n" +
                    "Select an engine under TTS Engine and click 'Setup TTS (GPU/CPU)'.",
                FontSize = 12.5,
                Foreground = textLight,
                TextWrapping = TextWrapping.Wrap,
                LineHeight = 18
            };
            bodyCard.Child = lblBody;
            Grid.SetRow(bodyCard, 1);
            grid.Children.Add(bodyCard);

            var footer = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("*,Auto"),
                Margin = new Thickness(0, 14, 0, 0)
            };
            var chkDontShow = new CheckBox
            {
                Content = "Don't show this message again",
                IsChecked = false,
                Foreground = textMuted,
                FontSize = 12,
                VerticalAlignment = VerticalAlignment.Center
            };
            Grid.SetColumn(chkDontShow, 0);
            footer.Children.Add(chkDontShow);

            var btnOk = new Button
            {
                Content = "OK",
                Width = 96,
                Height = 32,
                Background = greenOk,
                Foreground = Brushes.White,
                FontWeight = FontWeight.Bold,
                HorizontalContentAlignment = HorizontalAlignment.Center,
                VerticalContentAlignment = VerticalAlignment.Center,
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            btnOk.Click += (s, e) => dlg.Close();
            Grid.SetColumn(btnOk, 1);
            footer.Children.Add(btnOk);

            Grid.SetRow(footer, 2);
            grid.Children.Add(footer);
            dlg.Content = grid;

            await dlg.ShowDialog(this);
            if (chkDontShow.IsChecked == true)
            {
                dismissedQwen3Notice = true;
                SaveConfig();
            }
        }

        private async void OnUpdateBadgeClicked(object? sender, Avalonia.Interactivity.RoutedEventArgs e)
        {
            // Refresh the release assets when the previous check ran during packaging.
            if (latestUpdateInfo != null && latestUpdateInfo.IsNewer && latestUpdateInfo.DownloadUrl.Length > 0)
            {
                var dlg = new UpdateDialog(latestUpdateInfo, baseDir);
                await dlg.ShowDialog(this);
            }
            else
            {
                await RunUpdateCheckAsync(silent: false);
            }
        }

        private async Task RunUpdateCheckAsync(bool silent)
        {
            if (isCheckingUpdates) return;
            isCheckingUpdates = true;

            await Dispatcher.UIThread.InvokeAsync(() =>
            {
                btnUpdateBadge.Content = "Checking...";
                btnUpdateBadge.IsEnabled = false;
            });

            try
            {
                var info = await UpdateChecker.CheckForUpdateAsync(AppVersion, includePrereleases);
                latestUpdateInfo = info;

                await Dispatcher.UIThread.InvokeAsync(async () =>
                {
                    btnUpdateBadge.IsEnabled = true;

                    if (info != null && info.IsNewer)
                    {
                        if (info.IsPrerelease)
                        {
                            btnUpdateBadge.Content = $"Pre-Release: {info.TagName}";
                            btnUpdateBadge.Foreground = Brushes.White;
                            btnUpdateBadge.Background = amberWarn;
                            btnUpdateBadge.FontWeight = FontWeight.Bold;

                            AppendLog($"[UPDATE] A new pre-release (Beta) is available: {info.TagName} ({info.ReleaseName})", amberWarn);
                            AppendLog("  Click 'Pre-Release' in the top right to view details.", textLight);
                        }
                        else
                        {
                            btnUpdateBadge.Content = $"Update: {info.TagName}";
                            btnUpdateBadge.Foreground = Brushes.White;
                            btnUpdateBadge.Background = new SolidColorBrush(Color.FromRgb(170, 120, 15));
                            btnUpdateBadge.FontWeight = FontWeight.Bold;

                            AppendLog($"[UPDATE] A new version of LOTRO-TTS is available: {info.TagName} ({info.ReleaseName})", goldAccent);
                            AppendLog("  Click 'Update' in the top right to view details.", textLight);
                        }

                        if (!silent)
                        {
                            var dlg = new UpdateDialog(info, baseDir);
                            await dlg.ShowDialog(this);
                        }
                    }
                    else if (info != null)
                    {
                        btnUpdateBadge.Content = $"Up to Date ({AppVersion})";
                        btnUpdateBadge.Foreground = new SolidColorBrush(Color.FromRgb(110, 190, 120));
                        btnUpdateBadge.Background = new SolidColorBrush(Color.FromRgb(24, 34, 28));
                        btnUpdateBadge.FontWeight = FontWeight.Normal;

                        if (!silent)
                        {
                            AppendLog($"[OK] You are running the latest version of LOTRO-TTS ({AppVersion}).", greenOk);
                            string releaseDetails = !string.IsNullOrEmpty(info.TagName)
                                ? $"Latest release on GitHub: {info.TagName}"
                                : "";
                            if (!string.IsNullOrEmpty(info.ReleaseName) && info.ReleaseName != info.TagName)
                            {
                                releaseDetails += $" ({info.ReleaseName})";
                            }

                            string message = $"You are running the newest version of LOTRO-TTS ({AppVersion}). No update is required.";
                            if (!string.IsNullOrEmpty(releaseDetails))
                            {
                                message += $"\n\n{releaseDetails}";
                            }

                            await MessageDialog.ShowAsync(
                                this,
                                "LOTRO-TTS Update Check",
                                "You are up to date!",
                                message,
                                MessageDialogType.Success,
                                "https://github.com/ElianMoirtide/LOTRO-TTS/releases",
                                "View Releases"
                            );
                        }
                    }
                    else
                    {
                        btnUpdateBadge.Content = "Check for Updates";
                        btnUpdateBadge.Foreground = textMuted;
                        btnUpdateBadge.Background = bgCard;
                        btnUpdateBadge.FontWeight = FontWeight.Normal;

                        if (!silent)
                        {
                            AppendLog("[NOTICE] Update check failed: Could not connect to GitHub releases.", amberWarn);
                            await MessageDialog.ShowAsync(
                                this,
                                "LOTRO-TTS Update Check",
                                "Unable to Check for Updates",
                                "Could not connect to GitHub to check for updates.\n\nPlease verify your internet connection or check the GitHub releases page manually.",
                                MessageDialogType.Warning,
                                "https://github.com/ElianMoirtide/LOTRO-TTS/releases",
                                "Open GitHub Releases"
                            );
                        }
                    }
                });
            }
            catch (Exception ex)
            {
                await Dispatcher.UIThread.InvokeAsync(async () =>
                {
                    btnUpdateBadge.IsEnabled = true;
                    btnUpdateBadge.Content = "Check for Updates";
                    btnUpdateBadge.Foreground = textMuted;
                    btnUpdateBadge.Background = bgCard;
                    btnUpdateBadge.FontWeight = FontWeight.Normal;

                    if (!silent)
                    {
                        AppendLog($"[NOTICE] Update check failed: {ex.Message}", amberWarn);
                        await MessageDialog.ShowAsync(
                            this,
                            "LOTRO-TTS Update Check",
                            "Unable to Check for Updates",
                            $"An error occurred while checking for updates:\n\n{ex.Message}",
                            MessageDialogType.Warning,
                            "https://github.com/ElianMoirtide/LOTRO-TTS/releases",
                            "Open GitHub Releases"
                        );
                    }
                });
            }
            finally
            {
                isCheckingUpdates = false;
            }
        }
    }
}
