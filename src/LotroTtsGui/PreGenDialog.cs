using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;

namespace LotroTtsGui
{
    public sealed class PreGenPlayerProfile
    {
        public string Name { get; set; } = "";
        public string Race { get; set; } = "";
        public string Gender { get; set; } = "M";
        public string PlayerClass { get; set; } = "";

        public string ToSpec()
        {
            if (string.IsNullOrWhiteSpace(Name)) return "";
            string g = string.IsNullOrWhiteSpace(Gender)
                ? ""
                : (Gender.StartsWith("F", StringComparison.OrdinalIgnoreCase) ? "F" : "M");
            return $"{Name.Trim()}:{Race.Trim()}:{g}:{PlayerClass.Trim()}";
        }
    }

    public sealed class PreGenDialogOptions
    {
        public string BaseDir { get; set; } = "";
        public string PythonExe { get; set; } = "";
        public string TtsLang { get; set; } = "en";
        public string TtsEngine { get; set; } = "omnivoice";
        public string QwenModel { get; set; } = "0.6b";
        public string ComputeMode { get; set; } = "auto";
        public int Speed { get; set; } = 100;
        public int ParagraphPauseMs { get; set; } = 550;
        public bool NarratorMode { get; set; }
        public string NarratorVoice { get; set; } = "man_male_1";
        public int? CurrentZoneCategoryId { get; set; }
        public string? CurrentZoneName { get; set; }
        public PreGenPlayerProfile? DetectedPlayer { get; set; }
        public bool IsLiveServiceRunning { get; set; }
    }

    public sealed class PreGenDialog : Window
    {
        private sealed class ZoneEntry
        {
            public int CategoryId { get; set; }
            public string ZoneName { get; set; } = "";
            public string ZoneNameEn { get; set; } = "";
            public string RegionName { get; set; } = "";
            public int Quests { get; set; }
            public int Lines { get; set; }
            public int? MinLevel { get; set; }
            public int? MaxLevel { get; set; }

            public override string ToString()
            {
                string lvl = MinLevel.HasValue ? $"Lvl {MinLevel}-{MaxLevel}" : "Lvl -";
                string reg = string.IsNullOrWhiteSpace(RegionName) ? "" : $" [{RegionName}]";
                return $"{ZoneName}{reg}  —  {Quests} quests / {Lines} lines  ({lvl}, Cat #{CategoryId})";
            }
        }

        private sealed class PackEntry
        {
            public string PackId { get; set; } = "";
            public string Name { get; set; } = "";
            public string LevelRange { get; set; } = "";
            public int Quests { get; set; }
            public int Lines { get; set; }

            public override string ToString() =>
                $"{Name}  [Lvl {LevelRange}]  —  {Quests} quests / {Lines} lines";
        }

        private readonly PreGenDialogOptions opts;
        private readonly List<ZoneEntry> allZones = new();
        private readonly List<PackEntry> allPacks = new();
        private bool packMode;

        private Button btnTabZones = null!;
        private Button btnTabPacks = null!;
        private Button btnSelectCurrentZone = null!;
        private TextBox txtSearch = null!;
        private ListBox lstItems = null!;
        private TextBox txtCharacters = null!;
        private CheckBox chkIncludeDesc = null!;
        private CheckBox chkIncludeFriend = null!;
        private TextBlock lblSummary = null!;
        private ProgressBar progressBar = null!;
        private TextBlock lblProgress = null!;
        private TextBlock lblCacheInfo = null!;
        private Button btnCleanOutdated = null!;
        private Button btnClearAllCache = null!;
        private Button btnAnalyze = null!;
        private Button btnStartStop = null!;
        private Button btnClose = null!;

        private Process? runningProc;
        private readonly object procLock = new();
        private bool isRunning;

        // Theme brushes matching MainWindow
        private readonly IBrush bgDark = new SolidColorBrush(Color.FromRgb(20, 22, 28));
        private readonly IBrush bgCard = new SolidColorBrush(Color.FromRgb(30, 34, 43));
        private readonly IBrush bgInput = new SolidColorBrush(Color.FromRgb(16, 18, 24));
        private readonly IBrush borderBrush = new SolidColorBrush(Color.FromRgb(55, 60, 72));
        private readonly IBrush goldAccent = new SolidColorBrush(Color.FromRgb(212, 175, 55));
        private readonly IBrush textLight = new SolidColorBrush(Color.FromRgb(232, 234, 237));
        private readonly IBrush textMuted = new SolidColorBrush(Color.FromRgb(154, 160, 166));
        private readonly IBrush greenOk = new SolidColorBrush(Color.FromRgb(46, 160, 67));
        private readonly IBrush redStop = new SolidColorBrush(Color.FromRgb(196, 43, 28));
        private readonly IBrush amberWarn = new SolidColorBrush(Color.FromRgb(210, 153, 34));

        public PreGenDialog(PreGenDialogOptions options)
        {
            opts = options;
            Title = "LOTRO-TTS — Zone & Quest Pack Pre-Generator";
            Width = 780;
            Height = 660;
            MinWidth = 700;
            MinHeight = 580;
            WindowStartupLocation = WindowStartupLocation.CenterOwner;
            Background = bgDark;

            BuildUi();

            Loaded += async (_, _) =>
            {
                await LoadZonesAsync();
                await RefreshCacheStatsAsync();
            };
            Closing += (_, _) => CancelRunningProcess(forceKill: true);
        }

        private void BuildUi()
        {
            var root = new Grid
            {
                Margin = new Thickness(18, 14, 18, 16),
                RowDefinitions = new RowDefinitions("Auto,Auto,*,Auto,Auto,Auto")
            };

            // 0. Header
            var hdrStack = new StackPanel { Margin = new Thickness(0, 0, 0, 10) };
            hdrStack.Children.Add(new TextBlock
            {
                Text = "Pre-Generate Quest Audio & Karaoke Subtitles",
                FontSize = 18,
                FontWeight = FontWeight.Bold,
                Foreground = goldAccent
            });
            string engLabel = opts.TtsEngine == "qwen3" ? $"Qwen3-TTS ({opts.QwenModel.ToUpperInvariant()})" : opts.TtsEngine == "piper" ? "Piper (CPU)" : "OmniVoice";
            hdrStack.Children.Add(new TextBlock
            {
                Text = $"Engine: {engLabel}  |  Voice Lang: {opts.TtsLang.ToUpperInvariant()}  |  Compute: {opts.ComputeMode.ToUpperInvariant()}  |  Speed: {opts.Speed}%  |  Cache: OGG/Opus + Subtitles",
                FontSize = 11.5,
                Foreground = textMuted,
                Margin = new Thickness(0, 3, 0, 0)
            });
            if (opts.IsLiveServiceRunning)
            {
                hdrStack.Children.Add(new TextBlock
                {
                    Text = "Notice: The live LOTRO-TTS service is currently running. Stop it first if you have limited VRAM (<= 8 GB) before starting offline pre-generation.",
                    FontSize = 11.5,
                    Foreground = amberWarn,
                    TextWrapping = TextWrapping.Wrap,
                    Margin = new Thickness(0, 4, 0, 0)
                });
            }
            Grid.SetRow(hdrStack, 0);
            root.Children.Add(hdrStack);

            // 1. Mode tabs + Search + Current Zone quick button
            var filterGrid = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("Auto,6,Auto,10,*,10,Auto"),
                Margin = new Thickness(0, 0, 0, 8)
            };

            btnTabZones = CreateTabButton("Zones / Categories", active: true, () => SwitchMode(false));
            btnTabPacks = CreateTabButton("Quest Packs", active: false, () => SwitchMode(true));
            Grid.SetColumn(btnTabZones, 0);
            Grid.SetColumn(btnTabPacks, 2);
            filterGrid.Children.Add(btnTabZones);
            filterGrid.Children.Add(btnTabPacks);

            txtSearch = new TextBox
            {
                PlaceholderText = "Search zone, region, or category ID...",
                FontSize = 12,
                Background = bgInput,
                Foreground = textLight,
                BorderBrush = borderBrush
            };
            txtSearch.TextChanged += (_, _) => ApplyFilter();
            Grid.SetColumn(txtSearch, 4);
            filterGrid.Children.Add(txtSearch);

            btnSelectCurrentZone = new Button
            {
                Content = !string.IsNullOrWhiteSpace(opts.CurrentZoneName)
                    ? $"Current: {opts.CurrentZoneName}"
                    : "Current Zone",
                IsVisible = opts.CurrentZoneCategoryId.HasValue,
                Background = bgCard,
                Foreground = goldAccent,
                BorderBrush = goldAccent,
                BorderThickness = new Thickness(1),
                FontSize = 11.5,
                Padding = new Thickness(10, 5),
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            btnSelectCurrentZone.Click += (_, _) => SelectCurrentZone();
            Grid.SetColumn(btnSelectCurrentZone, 6);
            filterGrid.Children.Add(btnSelectCurrentZone);

            Grid.SetRow(filterGrid, 1);
            root.Children.Add(filterGrid);

            // 2. Zone / Pack list
            var listBorder = new Border
            {
                Background = bgInput,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(5),
                Padding = new Thickness(4),
                Margin = new Thickness(0, 0, 0, 10)
            };
            lstItems = new ListBox
            {
                SelectionMode = SelectionMode.Multiple,
                Background = Brushes.Transparent,
                Foreground = textLight,
                FontSize = 12
            };
            listBorder.Child = lstItems;
            Grid.SetRow(listBorder, 2);
            root.Children.Add(listBorder);

            // 3. Character profiles & options card
            var optCard = new Border
            {
                Background = bgCard,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(6),
                Padding = new Thickness(12, 8),
                Margin = new Thickness(0, 0, 0, 10)
            };
            var optStack = new StackPanel { Spacing = 6 };
            optStack.Children.Add(new TextBlock
            {
                Text = "Character Profile(s) for ${PLAYER}/${RACE}/${CLASS} placeholders (optional, one per line: Name:Race:M/F:Class):",
                FontSize = 11.5,
                Foreground = textMuted
            });

            string initialSpec = opts.DetectedPlayer?.ToSpec() ?? "";
            txtCharacters = new TextBox
            {
                Text = initialSpec,
                PlaceholderText = "e.g. Thorin:Dwarf:M:Guardian (leave empty for generic 'friend', add multiple lines for alts)",
                AcceptsReturn = true,
                Height = 52,
                FontSize = 12,
                Background = bgInput,
                Foreground = textLight,
                BorderBrush = borderBrush
            };
            optStack.Children.Add(txtCharacters);

            var chkRow = new WrapPanel { Orientation = Orientation.Horizontal };
            chkIncludeDesc = new CheckBox
            {
                Content = "Include Quest Log Descriptions (in addition to NPC dialogues)",
                IsChecked = false,
                Foreground = textLight,
                FontSize = 11.5,
                Margin = new Thickness(0, 0, 16, 0)
            };
            chkIncludeFriend = new CheckBox
            {
                Content = "Also generate generic 'friend' fallback",
                IsChecked = false,
                Foreground = textLight,
                FontSize = 11.5
            };
            chkRow.Children.Add(chkIncludeDesc);
            chkRow.Children.Add(chkIncludeFriend);
            optStack.Children.Add(chkRow);

            optCard.Child = optStack;
            Grid.SetRow(optCard, 3);
            root.Children.Add(optCard);

            // 4. Dry-run summary & progress bar
            var progCard = new Border
            {
                Background = bgCard,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(6),
                Padding = new Thickness(12, 8),
                Margin = new Thickness(0, 0, 0, 12)
            };
            var progStack = new StackPanel { Spacing = 5 };
            lblSummary = new TextBlock
            {
                Text = "Select one or more zones (Ctrl+Click for multiple) and click 'Analyze (Dry Run)' or 'Start Pre-Generation'.",
                FontSize = 11.5,
                Foreground = textLight,
                TextWrapping = TextWrapping.Wrap
            };
            progressBar = new ProgressBar
            {
                Minimum = 0,
                Maximum = 100,
                Value = 0,
                Height = 14
            };
            lblProgress = new TextBlock
            {
                Text = "Idle",
                FontSize = 11,
                Foreground = textMuted,
                TextTrimming = TextTrimming.CharacterEllipsis
            };
            progStack.Children.Add(lblSummary);
            progStack.Children.Add(progressBar);
            progStack.Children.Add(lblProgress);
            progCard.Child = progStack;
            Grid.SetRow(progCard, 4);
            root.Children.Add(progCard);

            // 5. Action Buttons + Cache Management
            var bottomStack = new StackPanel { Spacing = 8 };

            var cacheRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,6,Auto") };
            lblCacheInfo = new TextBlock
            {
                Text = "Cache: checking...",
                FontSize = 11,
                Foreground = textMuted,
                VerticalAlignment = VerticalAlignment.Center,
                TextTrimming = TextTrimming.CharacterEllipsis
            };
            Grid.SetColumn(lblCacheInfo, 0);
            cacheRow.Children.Add(lblCacheInfo);

            btnCleanOutdated = new Button
            {
                Content = "Clean Outdated Cache",
                Background = bgCard,
                Foreground = textMuted,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                Padding = new Thickness(10, 4),
                FontSize = 11,
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            ToolTip.SetTip(btnCleanOutdated, "Safely removes only outdated cache files from older LOTRO-TTS versions while keeping all current pre-generated files.");
            btnCleanOutdated.Click += async (_, _) => await RunCleanCacheAsync("outdated");
            Grid.SetColumn(btnCleanOutdated, 1);
            cacheRow.Children.Add(btnCleanOutdated);

            btnClearAllCache = new Button
            {
                Content = "Clear Audio Cache",
                Background = bgCard,
                Foreground = textMuted,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                Padding = new Thickness(10, 4),
                FontSize = 11,
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            ToolTip.SetTip(btnClearAllCache, "Deletes all cached audio, subtitles, and sentence chunks to free disk space (voice prompts stay cached).");
            btnClearAllCache.Click += async (_, _) => await OnClearAllCacheClickedAsync();
            Grid.SetColumn(btnClearAllCache, 3);
            cacheRow.Children.Add(btnClearAllCache);
            bottomStack.Children.Add(cacheRow);

            var btnGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,8,Auto,*,Auto") };
            btnAnalyze = new Button
            {
                Content = "Analyze (Dry Run)",
                Background = bgCard,
                Foreground = goldAccent,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                Padding = new Thickness(14, 7),
                FontSize = 12,
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            btnAnalyze.Click += async (_, _) => await RunAnalyzeAsync();
            Grid.SetColumn(btnAnalyze, 0);
            btnGrid.Children.Add(btnAnalyze);

            btnStartStop = new Button
            {
                Content = "Start Pre-Generation",
                Background = greenOk,
                Foreground = Brushes.White,
                FontWeight = FontWeight.Bold,
                Padding = new Thickness(18, 7),
                FontSize = 12.5,
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            btnStartStop.Click += async (_, _) => await OnStartStopClickedAsync();
            Grid.SetColumn(btnStartStop, 2);
            btnGrid.Children.Add(btnStartStop);

            btnClose = new Button
            {
                Content = "Close",
                Background = bgCard,
                Foreground = textLight,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                Padding = new Thickness(14, 7),
                FontSize = 12,
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            btnClose.Click += (_, _) => Close();
            Grid.SetColumn(btnClose, 4);
            btnGrid.Children.Add(btnClose);

            bottomStack.Children.Add(btnGrid);
            Grid.SetRow(bottomStack, 5);
            root.Children.Add(bottomStack);

            Content = root;
        }

        private Button CreateTabButton(string label, bool active, Action onClick)
        {
            var btn = new Button
            {
                Content = label,
                FontSize = 12,
                Padding = new Thickness(10, 5),
                BorderThickness = new Thickness(1),
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            StyleTab(btn, active);
            btn.Click += (_, _) => onClick();
            return btn;
        }

        private void StyleTab(Button btn, bool active)
        {
            btn.Background = active ? new SolidColorBrush(Color.FromRgb(64, 54, 30)) : bgCard;
            btn.BorderBrush = active ? goldAccent : borderBrush;
            btn.Foreground = active ? goldAccent : textMuted;
        }

        private void SwitchMode(bool packs)
        {
            packMode = packs;
            StyleTab(btnTabZones, !packs);
            StyleTab(btnTabPacks, packs);
            lstItems.SelectionMode = packs ? SelectionMode.Single : SelectionMode.Multiple;
            ApplyFilter();
        }

        private async Task LoadZonesAsync()
        {
            lblProgress.Text = "Loading zones from data/lotro.db...";
            try
            {
                string args = $"-u \"scripts/pregenerate_zone.py\" --list-zones --json --lang {opts.TtsLang}";
                var (exitCode, stdout, stderr) = await RunPythonCaptureAsync(args);
                if (exitCode != 0 || string.IsNullOrWhiteSpace(stdout))
                {
                    lblSummary.Text = $"Could not load zones from data/lotro.db: {stderr.Trim()}";
                    lblSummary.Foreground = redStop;
                    lblProgress.Text = "Failed to load zones";
                    return;
                }

                using var doc = JsonDocument.Parse(stdout);
                allZones.Clear();
                allPacks.Clear();
                if (doc.RootElement.TryGetProperty("zones", out var zp) && zp.ValueKind == JsonValueKind.Array)
                {
                    foreach (var el in zp.EnumerateArray())
                    {
                        allZones.Add(new ZoneEntry
                        {
                            CategoryId = el.GetProperty("category_id").GetInt32(),
                            ZoneName = el.GetProperty("zone_name").GetString() ?? "",
                            ZoneNameEn = el.GetProperty("zone_name_en").GetString() ?? "",
                            RegionName = el.GetProperty("region_name").GetString() ?? "",
                            Quests = el.GetProperty("quests").GetInt32(),
                            Lines = el.GetProperty("lines").GetInt32(),
                            MinLevel = el.TryGetProperty("min_level", out var ml) && ml.ValueKind == JsonValueKind.Number ? ml.GetInt32() : null,
                            MaxLevel = el.TryGetProperty("max_level", out var xl) && xl.ValueKind == JsonValueKind.Number ? xl.GetInt32() : null,
                        });
                    }
                }
                if (doc.RootElement.TryGetProperty("packs", out var pp) && pp.ValueKind == JsonValueKind.Array)
                {
                    foreach (var el in pp.EnumerateArray())
                    {
                        allPacks.Add(new PackEntry
                        {
                            PackId = el.GetProperty("pack_id").GetString() ?? "",
                            Name = el.GetProperty("name").GetString() ?? "",
                            LevelRange = el.GetProperty("level_range").GetString() ?? "",
                            Quests = el.GetProperty("quests").GetInt32(),
                            Lines = el.GetProperty("lines").GetInt32(),
                        });
                    }
                }

                ApplyFilter();
                if (opts.CurrentZoneCategoryId.HasValue)
                    SelectCurrentZone();
                lblProgress.Text = $"Loaded {allZones.Count} zones and {allPacks.Count} quest packs from lotro.db.";
            }
            catch (Exception ex)
            {
                lblSummary.Text = $"Error loading zones: {ex.Message}";
                lblSummary.Foreground = redStop;
            }
        }

        private void ApplyFilter()
        {
            string q = (txtSearch.Text ?? "").Trim().ToLowerInvariant();
            if (packMode)
            {
                var filtered = string.IsNullOrEmpty(q)
                    ? allPacks
                    : allPacks.Where(p => p.Name.ToLowerInvariant().Contains(q) || p.PackId.ToLowerInvariant().Contains(q) || p.LevelRange.ToLowerInvariant().Contains(q)).ToList();
                lstItems.ItemsSource = filtered;
            }
            else
            {
                var filtered = string.IsNullOrEmpty(q)
                    ? allZones
                    : allZones.Where(z =>
                        z.ZoneName.ToLowerInvariant().Contains(q)
                        || z.ZoneNameEn.ToLowerInvariant().Contains(q)
                        || z.RegionName.ToLowerInvariant().Contains(q)
                        || z.CategoryId.ToString().Contains(q)).ToList();
                lstItems.ItemsSource = filtered;
            }
        }

        private void SelectCurrentZone()
        {
            if (!opts.CurrentZoneCategoryId.HasValue) return;
            if (packMode) SwitchMode(false);
            txtSearch.Text = "";
            ApplyFilter();
            var match = allZones.FirstOrDefault(z => z.CategoryId == opts.CurrentZoneCategoryId.Value);
            if (match != null)
            {
                lstItems.SelectedItems?.Clear();
                lstItems.SelectedItem = match;
                lstItems.ScrollIntoView(match);
            }
        }

        private string? BuildSelectionArgs(out string label)
        {
            label = "";
            var selected = lstItems.SelectedItems;
            if (selected == null || selected.Count == 0) return null;

            var sb = new StringBuilder();
            if (packMode)
            {
                if (selected[0] is not PackEntry pe) return null;
                label = pe.Name;
                sb.Append($" --pack \"{pe.PackId}\"");
            }
            else
            {
                var cats = new List<string>();
                var names = new List<string>();
                foreach (var obj in selected)
                {
                    if (obj is ZoneEntry ze)
                    {
                        cats.Add(ze.CategoryId.ToString());
                        names.Add(ze.ZoneName);
                    }
                }
                if (cats.Count == 0) return null;
                label = names.Count <= 2 ? string.Join(", ", names) : $"{names[0]} (+{names.Count - 1} more)";
                sb.Append(" --category ").Append(string.Join(" ", cats));
            }

            string textTypes = (chkIncludeDesc.IsChecked ?? false) ? "bestower,dialog,description" : "bestower,dialog";
            sb.Append($" --text-types {textTypes}");
            sb.Append($" --lang {opts.TtsLang}");
            sb.Append($" --tts-engine {opts.TtsEngine}");
            if (opts.TtsEngine == "qwen3") sb.Append($" --qwen-model {opts.QwenModel}");
            sb.Append($" --device {opts.ComputeMode}");
            sb.Append($" --speed {opts.Speed}");
            sb.Append($" --paragraph-pause-ms {opts.ParagraphPauseMs}");
            if (opts.NarratorMode) sb.Append($" --narrator-mode --narrator-voice \"{opts.NarratorVoice}\"");
            if (chkIncludeFriend.IsChecked ?? false) sb.Append(" --include-default-friend");

            var charSpecs = (txtCharacters.Text ?? "")
                .Split(new[] { '\r', '\n', ';' }, StringSplitOptions.RemoveEmptyEntries)
                .Select(s => s.Trim())
                .Where(s => !string.IsNullOrWhiteSpace(s))
                .ToList();
            if (charSpecs.Count > 0)
            {
                sb.Append(" --characters");
                foreach (var cs in charSpecs)
                    sb.Append($" \"{cs.Replace("\"", "")}\"");
            }

            return sb.ToString();
        }

        private async Task RunAnalyzeAsync()
        {
            if (isRunning) return;
            string? selArgs = BuildSelectionArgs(out string label);
            if (selArgs == null)
            {
                lblSummary.Text = "Please select at least one zone or quest pack first.";
                lblSummary.Foreground = amberWarn;
                return;
            }

            btnAnalyze.IsEnabled = false;
            btnStartStop.IsEnabled = false;
            lblProgress.Text = $"Analyzing '{label}'...";
            try
            {
                string args = $"-u \"scripts/pregenerate_zone.py\"{selArgs} --dry-run --json";
                var (code, stdout, stderr) = await RunPythonCaptureAsync(args);
                if (code != 0 || string.IsNullOrWhiteSpace(stdout))
                {
                    lblSummary.Text = $"Analysis failed: {stderr.Trim()}";
                    lblSummary.Foreground = redStop;
                    lblProgress.Text = "Error";
                    return;
                }

                // Extract last JSON line in case warnings appeared earlier
                string jsonLine = stdout.Split('\n', StringSplitOptions.RemoveEmptyEntries).LastOrDefault(l => l.TrimStart().StartsWith("{")) ?? stdout;
                using var doc = JsonDocument.Parse(jsonLine);
                var r = doc.RootElement;
                int quests = r.TryGetProperty("matched_quests", out var p) ? p.GetInt32() : 0;
                int total = r.TryGetProperty("total_dialogues", out p) ? p.GetInt32() : 0;
                int cached = r.TryGetProperty("already_cached", out p) ? p.GetInt32() : 0;
                int pending = r.TryGetProperty("pending_dialogues", out p) ? p.GetInt32() : 0;
                int uniqChunks = r.TryGetProperty("unique_syntheses", out p) ? p.GetInt32() : 0;
                int reused = (r.TryGetProperty("reused_from_disk", out p) ? p.GetInt32() : 0)
                           + (r.TryGetProperty("reused_across_alts", out var p2) ? p2.GetInt32() : 0);
                double estMb = r.TryGetProperty("est_size_mb", out p) ? p.GetDouble() : 0.0;
                string fmt = r.TryGetProperty("format", out p) ? p.GetString() ?? "OGG/Opus" : "OGG/Opus";

                lblSummary.Foreground = pending == 0 ? greenOk : textLight;
                lblSummary.Text =
                    $"[{label}]  {quests} quests  |  {total} dialogues ({cached} cached, {pending} pending)\n" +
                    $"Chunks to synthesize: {uniqChunks} ({reused} reused across alts/cache)  |  Est. disk: ~{estMb:F1} MB ({fmt})";
                progressBar.Value = total > 0 ? (cached * 100.0 / total) : 100.0;
                lblProgress.Text = pending == 0 ? "Already 100% cached!" : "Ready to start pre-generation.";
            }
            catch (Exception ex)
            {
                lblSummary.Text = $"Analysis error: {ex.Message}";
                lblSummary.Foreground = redStop;
            }
            finally
            {
                btnAnalyze.IsEnabled = true;
                btnStartStop.IsEnabled = true;
            }
        }

        private async Task OnStartStopClickedAsync()
        {
            if (isRunning)
            {
                lblProgress.Text = "Stopping cleanly after current sentence...";
                btnStartStop.IsEnabled = false;
                CancelRunningProcess(forceKill: false);
                return;
            }

            string? selArgs = BuildSelectionArgs(out string label);
            if (selArgs == null)
            {
                lblSummary.Text = "Please select at least one zone or quest pack first.";
                lblSummary.Foreground = amberWarn;
                return;
            }

            isRunning = true;
            btnAnalyze.IsEnabled = false;
            btnCleanOutdated.IsEnabled = false;
            btnClearAllCache.IsEnabled = false;
            lstItems.IsEnabled = false;
            txtCharacters.IsEnabled = false;
            btnStartStop.Content = "Stop Pre-Generation";
            btnStartStop.Background = redStop;
            progressBar.Value = 0;
            lblSummary.Foreground = textLight;
            lblSummary.Text = $"Pre-generating '{label}'... Loading TTS model & checking cache...";
            lblProgress.Text = "Initializing engine...";

            string args = $"-u \"scripts/pregenerate_zone.py\"{selArgs} --gui-progress";
            int exitCode = await Task.Run(() => RunPreGenStreaming(args, label));

            isRunning = false;
            btnAnalyze.IsEnabled = true;
            btnCleanOutdated.IsEnabled = true;
            btnClearAllCache.IsEnabled = true;
            lstItems.IsEnabled = true;
            txtCharacters.IsEnabled = true;
            btnStartStop.IsEnabled = true;
            btnStartStop.Content = "Start Pre-Generation";
            btnStartStop.Background = greenOk;

            if (exitCode != 0 && lblProgress.Text.StartsWith("Initializing", StringComparison.Ordinal))
            {
                lblSummary.Foreground = redStop;
                lblSummary.Text = $"Pre-generation exited with code {exitCode}. Check your TTS setup/VRAM.";
            }
            await RefreshCacheStatsAsync();
        }

        private async Task RefreshCacheStatsAsync()
        {
            try
            {
                var (code, stdout, _) = await RunPythonCaptureAsync("-u \"scripts/pregenerate_zone.py\" --cache-stats --json");
                if (code != 0 || string.IsNullOrWhiteSpace(stdout)) return;
                string jsonLine = stdout.Split('\n', StringSplitOptions.RemoveEmptyEntries).LastOrDefault(l => l.TrimStart().StartsWith("{")) ?? stdout;
                using var doc = JsonDocument.Parse(jsonLine);
                var r = doc.RootElement;
                double totalMb = r.TryGetProperty("total_mb", out var p) ? p.GetDouble() : 0.0;
                double outMb = r.TryGetProperty("outdated_mb", out p) ? p.GetDouble() : 0.0;
                int audioN = r.TryGetProperty("audio_files", out p) ? p.GetInt32() : 0;
                int chunkN = r.TryGetProperty("chunk_files", out p) ? p.GetInt32() : 0;
                int outN = r.TryGetProperty("outdated_files", out p) ? p.GetInt32() : 0;

                lblCacheInfo.Text = outN > 0
                    ? $"Cache: {totalMb:F1} MB ({audioN} audio, {chunkN} chunks)  |  Outdated: {outMb:F1} MB ({outN} files)"
                    : $"Cache: {totalMb:F1} MB ({audioN} audio, {chunkN} chunks)  |  Up to date";
                lblCacheInfo.Foreground = outN > 0 ? amberWarn : textMuted;
                btnCleanOutdated.IsEnabled = !isRunning && outN > 0;
            }
            catch { }
        }

        private async Task OnClearAllCacheClickedAsync()
        {
            if (isRunning) return;
            bool confirmed = false;
            var dlg = new Window
            {
                Title = "LOTRO-TTS — Clear Audio Cache",
                Width = 460,
                SizeToContent = SizeToContent.Height,
                WindowStartupLocation = WindowStartupLocation.CenterOwner,
                Background = bgDark,
                CanResize = false
            };
            var stack = new StackPanel { Margin = new Thickness(20), Spacing = 12 };
            stack.Children.Add(new TextBlock
            {
                Text = "Clear all cached quest audio?",
                FontSize = 16,
                FontWeight = FontWeight.Bold,
                Foreground = amberWarn
            });
            stack.Children.Add(new TextBlock
            {
                Text = "This deletes all pre-generated and cached audio dialogues, subtitle timings, and multi-alt sentence chunks from cache/ to free disk space.\n\nVoice clone prompts (cache/prompts) and your database (lotro.db) will NOT be deleted.",
                FontSize = 12.5,
                Foreground = textLight,
                TextWrapping = TextWrapping.Wrap
            });
            var btns = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                HorizontalAlignment = HorizontalAlignment.Right,
                Spacing = 10
            };
            var btnCancel = new Button
            {
                Content = "Cancel",
                Background = bgCard,
                Foreground = textLight,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                Padding = new Thickness(14, 6),
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            btnCancel.Click += (_, _) => dlg.Close();
            var btnConfirm = new Button
            {
                Content = "Clear Audio Cache",
                Background = redStop,
                Foreground = Brushes.White,
                FontWeight = FontWeight.SemiBold,
                Padding = new Thickness(14, 6),
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            btnConfirm.Click += (_, _) => { confirmed = true; dlg.Close(); };
            btns.Children.Add(btnCancel);
            btns.Children.Add(btnConfirm);
            stack.Children.Add(btns);
            dlg.Content = stack;

            await dlg.ShowDialog(this);
            if (!confirmed) return;
            await RunCleanCacheAsync("all");
        }

        private async Task RunCleanCacheAsync(string mode)
        {
            if (isRunning) return;
            btnCleanOutdated.IsEnabled = false;
            btnClearAllCache.IsEnabled = false;
            try
            {
                var (code, stdout, _) = await RunPythonCaptureAsync($"-u \"scripts/pregenerate_zone.py\" --clean-cache {mode} --json");
                if (code == 0 && !string.IsNullOrWhiteSpace(stdout))
                {
                    string jsonLine = stdout.Split('\n', StringSplitOptions.RemoveEmptyEntries).LastOrDefault(l => l.TrimStart().StartsWith("{")) ?? stdout;
                    using var doc = JsonDocument.Parse(jsonLine);
                    var r = doc.RootElement;
                    int removed = r.TryGetProperty("removed_files", out var p) ? p.GetInt32() : 0;
                    double freedMb = r.TryGetProperty("removed_mb", out p) ? p.GetDouble() : 0.0;
                    lblProgress.Text = $"Cleaned {removed} cache file(s) ({freedMb:F1} MB freed).";
                }
            }
            catch { }
            finally
            {
                btnClearAllCache.IsEnabled = true;
                await RefreshCacheStatsAsync();
            }
        }

        private int RunPreGenStreaming(string pythonArgs, string label)
        {
            var psi = new ProcessStartInfo
            {
                FileName = opts.PythonExe,
                Arguments = pythonArgs,
                WorkingDirectory = opts.BaseDir,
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

            using var proc = new Process { StartInfo = psi };
            lock (procLock) runningProc = proc;

            string lastError = "";
            proc.OutputDataReceived += (_, ev) =>
            {
                if (ev.Data == null) return;
                HandleProgressLine(ev.Data, label);
            };
            proc.ErrorDataReceived += (_, ev) =>
            {
                if (ev.Data == null) return;
                string line = ev.Data.Trim();
                if (!string.IsNullOrEmpty(line)) lastError = line;
            };

            try
            {
                proc.Start();
                proc.BeginOutputReadLine();
                proc.BeginErrorReadLine();
                proc.WaitForExit();
                if (proc.ExitCode != 0 && !string.IsNullOrEmpty(lastError))
                {
                    Dispatcher.UIThread.Post(() =>
                    {
                        lblSummary.Foreground = redStop;
                        lblSummary.Text = $"Error: {lastError}";
                    });
                }
                return proc.ExitCode;
            }
            catch (Exception ex)
            {
                Dispatcher.UIThread.Post(() =>
                {
                    lblSummary.Foreground = redStop;
                    lblSummary.Text = $"Failed to launch pre-generator: {ex.Message}";
                });
                return -1;
            }
            finally
            {
                lock (procLock)
                {
                    if (ReferenceEquals(runningProc, proc))
                        runningProc = null;
                }
            }
        }

        private void HandleProgressLine(string line, string label)
        {
            const string prefix = "[PREGEN_PROGRESS]";
            if (!line.StartsWith(prefix, StringComparison.Ordinal)) return;
            try
            {
                using var doc = JsonDocument.Parse(line.Substring(prefix.Length));
                var r = doc.RootElement;
                string state = r.TryGetProperty("state", out var p) ? p.GetString() ?? "" : "";
                int done = r.TryGetProperty("done", out p) ? p.GetInt32() : 0;
                int total = r.TryGetProperty("total", out p) ? p.GetInt32() : 0;
                int cached = r.TryGetProperty("already_cached", out p) ? p.GetInt32() : 0;
                int gen = r.TryGetProperty("generated", out p) ? p.GetInt32() : 0;
                double elapsed = r.TryGetProperty("elapsed_s", out p) ? p.GetDouble() : 0.0;
                double eta = r.TryGetProperty("eta_s", out p) ? p.GetDouble() : 0.0;
                string qTitle = r.TryGetProperty("quest_title", out p) ? p.GetString() ?? "" : "";
                string npc = r.TryGetProperty("npc_name", out p) ? p.GetString() ?? "" : "";

                Dispatcher.UIThread.Post(() =>
                {
                    double pct = total > 0 ? Math.Clamp(done * 100.0 / total, 0.0, 100.0) : 100.0;
                    progressBar.Value = pct;
                    if (state == "done")
                    {
                        lblSummary.Foreground = greenOk;
                        lblSummary.Text = $"Completed [{label}]! Generated {gen} dialogues ({cached} already cached) in {FormatDuration(elapsed)}.";
                        lblProgress.Text = "Done (100%)";
                    }
                    else if (state == "canceled")
                    {
                        lblSummary.Foreground = amberWarn;
                        lblSummary.Text = $"Stopped [{label}]: {gen}/{total} dialogues generated and saved cleanly to cache.";
                        lblProgress.Text = $"Stopped at {pct:F0}%";
                    }
                    else
                    {
                        lblSummary.Foreground = textLight;
                        lblSummary.Text = $"Pre-generating [{label}]: {done}/{total} ({pct:F1}%)  |  Already cached: {cached}  |  ETA: {(done > 0 ? FormatDuration(eta) : "calculating...")}";
                        lblProgress.Text = string.IsNullOrEmpty(qTitle) ? "Synthesizing..." : $"{qTitle} — {npc}";
                    }
                });
            }
            catch { }
        }

        private static string FormatDuration(double sec)
        {
            if (sec < 60) return $"{sec:F0}s";
            var ts = TimeSpan.FromSeconds(sec);
            return ts.TotalHours >= 1 ? $"{(int)ts.TotalHours}h {ts.Minutes}m" : $"{ts.Minutes}m {ts.Seconds}s";
        }

        private void CancelRunningProcess(bool forceKill)
        {
            Process? p;
            lock (procLock) p = runningProc;
            if (p == null) return;
            try
            {
                if (p.HasExited) return;
                if (!forceKill)
                {
                    try
                    {
                        p.StandardInput.WriteLine("CANCEL");
                        p.StandardInput.Flush();
                        return;
                    }
                    catch { }
                }
                p.Kill(entireProcessTree: true);
            }
            catch { }
        }

        private Task<(int Code, string Stdout, string Stderr)> RunPythonCaptureAsync(string args)
        {
            return Task.Run(() =>
            {
                var psi = new ProcessStartInfo
                {
                    FileName = opts.PythonExe,
                    Arguments = args,
                    WorkingDirectory = opts.BaseDir,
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
                if (p == null) return (-1, "", "Could not start Python");
                string stdout = p.StandardOutput.ReadToEnd();
                string stderr = p.StandardError.ReadToEnd();
                p.WaitForExit();
                return (p.ExitCode, stdout, stderr);
            });
        }
    }
}
