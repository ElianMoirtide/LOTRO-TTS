using System;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;

namespace LotroTtsGui
{
    public class SetupAiDialog : Window
    {
        public string SelectedEngine { get; private set; } = "omnivoice";
        public string SelectedModel { get; private set; } = "0.6b";
        public string? SelectedMode { get; private set; }

        private ComboBox cmbEngine = null!;
        private StackPanel pnlQwenModel = null!;
        private ComboBox cmbQwenModel = null!;
        private TextBlock lblAmdTitle = null!;
        private TextBlock lblAmdDesc = null!;
        private TextBlock lblAmdWarn = null!;
        private readonly string language;
        private readonly TextBlock estimate = new() { TextWrapping = TextWrapping.Wrap, FontSize = 12 };
        private Border nvidiaCard = null!;
        private Border amdCard = null!;
        private Border cpuCard = null!;
        private TextBlock lblCpuDesc = null!;
        private (string name, double computeCap, bool isBlackwell, bool isNvidia, bool isAmd) detectedGpu;

        private readonly IBrush bgDark = new SolidColorBrush(Color.FromRgb(20, 22, 28));
        private readonly IBrush bgCard = new SolidColorBrush(Color.FromRgb(30, 34, 43));
        private readonly IBrush bgCardHover = new SolidColorBrush(Color.FromRgb(38, 43, 54));
        private readonly IBrush borderBrush = new SolidColorBrush(Color.FromRgb(55, 60, 72));
        private readonly IBrush goldAccent = new SolidColorBrush(Color.FromRgb(212, 175, 55));
        private readonly IBrush textLight = new SolidColorBrush(Color.FromRgb(232, 234, 237));
        private readonly IBrush textMuted = new SolidColorBrush(Color.FromRgb(154, 160, 166));
        private readonly IBrush amberWarn = new SolidColorBrush(Color.FromRgb(225, 165, 40));
        private readonly IBrush greenOk = new SolidColorBrush(Color.FromRgb(60, 180, 80));
        private readonly IBrush redAmd = new SolidColorBrush(Color.FromRgb(220, 75, 65));

        public SetupAiDialog(string initialEngine = "omnivoice", string initialModel = "0.6b", string language = "de")
        {
            this.language = language;
            SelectedEngine = initialEngine is "piper" or "qwen3" ? initialEngine : "omnivoice";
            SelectedModel = (initialModel ?? "0.6b").Trim().ToLowerInvariant() == "1.7b" ? "1.7b" : "0.6b";

            Title = "LOTRO-TTS — Setup TTS Engine & Hardware Acceleration";
            Width = 720;
            Height = 680;
            MinWidth = 660;
            MinHeight = 580;
            WindowStartupLocation = WindowStartupLocation.CenterOwner;
            Background = bgDark;
            CanResize = false;

            InitializeUi();
        }

        private void InitializeUi()
        {
            detectedGpu = DetectGpuHardware();
            var gpu = detectedGpu;

            var mainGrid = new Grid
            {
                Margin = new Thickness(20),
                RowDefinitions = new RowDefinitions("Auto,Auto,Auto,Auto,Auto,Auto,*")
            };

            // 0. Header
            var headerStack = new StackPanel
            {
                Margin = new Thickness(0, 0, 0, 12)
            };
            var lblTitle = new TextBlock
            {
                Text = "Choose TTS Engine & Hardware Acceleration",
                FontSize = 18,
                FontWeight = FontWeight.Bold,
                Foreground = goldAccent
            };
            var lblSubtitle = new TextBlock
            {
                Text = "Click a hardware card to install. Estimates include first use and vary by platform and GPU.",
                FontSize = 13,
                Foreground = textLight,
                Margin = new Thickness(0, 4, 0, 0)
            };
            headerStack.Children.Add(lblTitle);
            headerStack.Children.Add(lblSubtitle);
            Grid.SetRow(headerStack, 0);
            mainGrid.Children.Add(headerStack);

            // 1. Engine & conditional Qwen3 Model selector bar
            var engineCard = new Border
            {
                Background = bgCard,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(6),
                Padding = new Thickness(12, 10),
                Margin = new Thickness(0, 0, 0, 12)
            };
            var engineStack = new StackPanel { Spacing = 8 };

            var engRow = new StackPanel { Spacing = 4 };
            engRow.Children.Add(new TextBlock
            {
                Text = "TTS Engine:",
                FontSize = 11.5,
                Foreground = textMuted
            });
            cmbEngine = new ComboBox
            {
                HorizontalAlignment = HorizontalAlignment.Stretch,
                FontSize = 12.5,
                ItemsSource = new[]
                {
                    "omnivoice — OmniVoice (Highest Quality — NVIDIA / Low-End GPU / AMD ROCm / CPU)",
                    "qwen3 — Qwen3-TTS (Voice cloning — CUDA / Vulkan / CPU)",
                    "piper — Piper (Older CPUs — one narrator, no voice cloning)"
                },
                SelectedIndex = SelectedEngine == "piper" ? 2 : SelectedEngine == "qwen3" ? 1 : 0
            };
            engRow.Children.Add(cmbEngine);
            engineStack.Children.Add(engRow);

            pnlQwenModel = new StackPanel
            {
                Spacing = 4,
                IsVisible = SelectedEngine == "qwen3"
            };
            pnlQwenModel.Children.Add(new TextBlock
            {
                Text = "Qwen3-TTS Model Size:",
                FontSize = 11.5,
                Foreground = textMuted
            });
            cmbQwenModel = new ComboBox
            {
                HorizontalAlignment = HorizontalAlignment.Stretch,
                FontSize = 12.5,
                ItemsSource = new[]
                {
                    "0.6b — 0.6B Base (~1.9 GB model, lower memory use)",
                    "1.7b — 1.7B Base (~2.6 GB, higher quality)"
                },
                SelectedIndex = SelectedModel == "1.7b" ? 1 : 0
            };
            cmbQwenModel.SelectionChanged += (s, e) =>
            {
                SelectedModel = cmbQwenModel.SelectedIndex == 1 ? "1.7b" : "0.6b";
                UpdateDynamicCardLabels();
            };
            pnlQwenModel.Children.Add(cmbQwenModel);
            engineStack.Children.Add(pnlQwenModel);

            estimate.Foreground = amberWarn;
            engineStack.Children.Add(estimate);
            engineCard.Child = engineStack;
            Grid.SetRow(engineCard, 1);
            mainGrid.Children.Add(engineCard);

            // 2. NVIDIA Option
            string nvidiaTitle;
            string nvidiaDesc;
            string selectedNvidiaMode = "nvidia";

            if (gpu.isNvidia)
            {
                if (gpu.isBlackwell)
                {
                    nvidiaTitle = $"NVIDIA GPU (CUDA 13.0) — Detected: {gpu.name}";
                    nvidiaDesc = "Blackwell architecture (sm_120) detected.\nNative CUDA 13 acceleration (also supports Low-End GPU <= 6 GB VRAM mode).";
                    selectedNvidiaMode = "cu130";
                }
                else
                {
                    nvidiaTitle = $"NVIDIA GPU (CUDA 12) — Detected: {gpu.name}";
                    nvidiaDesc = "For GeForce RTX (2000 / 3000 / 4000) and GTX 1600 Series.\nFastest synthesis speed (Low-End GPU <= 6 GB VRAM mode supported for both engines).";
                    selectedNvidiaMode = "cu126";
                }
            }
            else
            {
                nvidiaTitle = "NVIDIA GPU (CUDA 12 / 13) — Auto-Detects Architecture";
                nvidiaDesc = "For GeForce RTX (2000–5000) and GTX 1600 Series.\nAutomatically detects Blackwell sm_120 (RTX 50xx) or earlier generation.";
            }

            nvidiaCard = CreateOptionCard(
                nvidiaTitle,
                greenOk,
                nvidiaDesc,
                null,
                () => SelectAndClose(selectedNvidiaMode)
            );
            Grid.SetRow(nvidiaCard, 2);
            mainGrid.Children.Add(nvidiaCard);

            // 3. AMD / Vulkan Option (adapts dynamically to OmniVoice ROCm vs Qwen3 Vulkan)
            var amdCardTuple = CreateDynamicOptionCard(
                redAmd,
                () => SelectAndClose(SelectedEngine == "qwen3" ? "vulkan" : "amd")
            );
            amdCard = amdCardTuple.card;
            lblAmdTitle = amdCardTuple.title;
            lblAmdDesc = amdCardTuple.desc;
            lblAmdWarn = amdCardTuple.warn;
            Grid.SetRow(amdCardTuple.card, 3);
            mainGrid.Children.Add(amdCardTuple.card);

            // 4. CPU Option
            var cpuCardTuple = CreateDynamicOptionCard(
                Brushes.White,
                () => SelectAndClose("cpu")
            );
            cpuCard = cpuCardTuple.card;
            cpuCardTuple.title.Text = "CPU Mode";
            lblCpuDesc = cpuCardTuple.desc;
            cpuCardTuple.warn.IsVisible = false;
            Grid.SetRow(cpuCardTuple.card, 4);
            mainGrid.Children.Add(cpuCardTuple.card);

            // 5. Cancel Button
            var btnCancel = new Button
            {
                Content = "Cancel",
                HorizontalAlignment = HorizontalAlignment.Right,
                VerticalAlignment = VerticalAlignment.Bottom,
                Width = 110,
                Height = 34,
                Background = bgCard,
                Foreground = textMuted,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                Cursor = new Cursor(StandardCursorType.Hand),
                Margin = new Thickness(0, 10, 0, 0)
            };
            btnCancel.Click += (s, e) => { SelectedMode = null; Close(); };
            Grid.SetRow(btnCancel, 5);
            mainGrid.Children.Add(btnCancel);

            cmbEngine.SelectionChanged += (s, e) =>
            {
                SelectedEngine = cmbEngine.SelectedIndex switch { 2 => "piper", 1 => "qwen3", _ => "omnivoice" };
                pnlQwenModel.IsVisible = SelectedEngine == "qwen3";
                UpdateDynamicCardLabels();
            };

            UpdateDynamicCardLabels();
            Content = new ScrollViewer { Content = mainGrid };
        }

        private void UpdateDynamicCardLabels()
        {
            bool piper = SelectedEngine == "piper";
            nvidiaCard.IsVisible = amdCard.IsVisible = !piper;
            cpuCard.IsVisible = true;
            if (piper)
            {
                cpuCard.IsVisible = language is "de" or "en" or "fr" or "es";
                estimate.Text = cpuCard.IsVisible
                    ? $"Piper {language.ToUpperInvariant()} • ~0.2–0.4 GB download • Allow 2 GB free space"
                    : "Piper supports DE, EN, FR and ES. Cancel and change the spoken language first.";
                lblCpuDesc.Text = "Install one local narrator for all characters. No GPU or PyTorch required.\nNo voice cloning or machine translation. Run setup again to add another language.";
                return;
            }
            bool isQwen = SelectedEngine == "qwen3";
            estimate.Text = isQwen
                ? (SelectedModel == "1.7b" ? "Download ~3–5 GB • Allow 9 GB free" : "Download ~2–4 GB • Allow 8 GB free")
                : "Download ~3–10 GB • Allow 20 GB free";

            if (isQwen)
            {
                lblAmdTitle.Text = detectedGpu.isAmd
                    ? $"AMD / Intel GPU (Vulkan) — Detected: {detectedGpu.name}"
                    : "AMD / Intel GPU (Vulkan — Universal GPU Acceleration)";
                lblAmdDesc.Text = "Works on nearly all AMD Radeon (RX 5000 / 6000 / 7000 / 9000), Intel Arc & modern integrated GPUs via Vulkan.\nFast GPU acceleration without extra driver setup!";
                lblAmdWarn.IsVisible = false;
                lblCpuDesc.Text = "Voice cloning may take minutes per sentence on older CPUs, even with 0.6B.\nTry Piper for a lightweight narrator.";
            }
            else
            {
                lblAmdTitle.Text = detectedGpu.isAmd
                    ? $"AMD GPU (ROCm 6.x / 10.x) — Detected: {detectedGpu.name}"
                    : "AMD GPU (ROCm 6.x / 10.x)";
                lblAmdDesc.Text = "For modern Radeon RX 7000 / 9000 Series (RDNA 3/4) & Ryzen 700M / 800M APUs (780M, 890M).\nUnsupported APUs/iGPUs automatically fall back to CPU at runtime if ROCm kernels are missing.";
                lblAmdWarn.Text = "Tip: For older AMD GPUs (RX 5000 / 6000) or Intel Arc, switch Engine above to 'Qwen3-TTS' and choose Vulkan!";
                lblAmdWarn.IsVisible = true;
                lblCpuDesc.Text = "GPU recommended. CPU cloning may take minutes per sentence and stall between lines.\nOn older PCs select Piper above for a lightweight narrator.";
            }
        }

        private (Border card, TextBlock title, TextBlock desc, TextBlock warn) CreateDynamicOptionCard(IBrush titleBrush, Action onClick)
        {
            var card = new Border
            {
                Background = bgCard,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(6),
                Padding = new Thickness(14, 12),
                Margin = new Thickness(0, 0, 0, 10),
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            var stack = new StackPanel { Spacing = 4 };
            var lblT = new TextBlock { FontSize = 14, FontWeight = FontWeight.Bold, Foreground = titleBrush, TextWrapping = TextWrapping.Wrap };
            var lblD = new TextBlock { FontSize = 12, Foreground = textMuted, TextWrapping = TextWrapping.Wrap };
            var lblW = new TextBlock { FontSize = 11.5, FontWeight = FontWeight.SemiBold, Foreground = amberWarn, TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 3, 0, 0) };
            stack.Children.Add(lblT);
            stack.Children.Add(lblD);
            stack.Children.Add(lblW);
            card.Child = stack;
            card.PointerEntered += (s, e) => { card.Background = bgCardHover; card.BorderBrush = goldAccent; };
            card.PointerExited += (s, e) => { card.Background = bgCard; card.BorderBrush = borderBrush; };
            card.PointerPressed += (s, e) => onClick();
            return (card, lblT, lblD, lblW);
        }

        private static (string name, double computeCap, bool isBlackwell, bool isNvidia, bool isAmd) DetectGpuHardware()
        {
            string gpuName = "";
            double computeCap = 0.0;
            bool isBlackwell = false;
            bool isNvidia = false;
            bool isAmd = false;

            // 1. Check nvidia-smi
            try
            {
                var psi = new System.Diagnostics.ProcessStartInfo
                {
                    FileName = "nvidia-smi",
                    Arguments = "--query-gpu=name,compute_cap --format=csv,noheader",
                    RedirectStandardOutput = true,
                    UseShellExecute = false,
                    CreateNoWindow = true
                };
                using var p = System.Diagnostics.Process.Start(psi);
                if (p != null)
                {
                    string output = p.StandardOutput.ReadToEnd().Trim();
                    p.WaitForExit(1000);
                    if (!string.IsNullOrEmpty(output))
                    {
                        var lines = output.Split(new[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
                        if (lines.Length > 0)
                        {
                            var parts = lines[0].Split(',');
                            gpuName = parts[0].Trim();
                            isNvidia = true;
                            if (parts.Length > 1 && double.TryParse(parts[1].Trim(), System.Globalization.NumberStyles.Any, System.Globalization.CultureInfo.InvariantCulture, out double cap))
                            {
                                computeCap = cap;
                                isBlackwell = cap >= 12.0;
                            }
                            if (!isBlackwell && System.Text.RegularExpressions.Regex.IsMatch(gpuName, @"RTX\s*50\d\d", System.Text.RegularExpressions.RegexOptions.IgnoreCase))
                            {
                                isBlackwell = true;
                            }
                        }
                    }
                }
            }
            catch { }

            // 2. Fallback on Windows: PowerShell Get-CimInstance
            if (string.IsNullOrEmpty(gpuName) && OperatingSystem.IsWindows())
            {
                try
                {
                    var psi = new System.Diagnostics.ProcessStartInfo
                    {
                        FileName = "powershell",
                        Arguments = "-NoProfile -Command \"Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name }\"",
                        RedirectStandardOutput = true,
                        UseShellExecute = false,
                        CreateNoWindow = true
                    };
                    using var p = System.Diagnostics.Process.Start(psi);
                    if (p != null)
                    {
                        string output = p.StandardOutput.ReadToEnd();
                        p.WaitForExit(1500);
                        foreach (var raw in output.Split(new[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries))
                        {
                            string line = raw.Trim();
                            if (System.Text.RegularExpressions.Regex.IsMatch(line, @"NVIDIA|GeForce|RTX|GTX", System.Text.RegularExpressions.RegexOptions.IgnoreCase))
                            {
                                gpuName = line;
                                isNvidia = true;
                                if (System.Text.RegularExpressions.Regex.IsMatch(line, @"RTX\s*50\d\d", System.Text.RegularExpressions.RegexOptions.IgnoreCase))
                                {
                                    isBlackwell = true;
                                }
                                break;
                            }
                            else if (System.Text.RegularExpressions.Regex.IsMatch(line, @"Radeon|AMD", System.Text.RegularExpressions.RegexOptions.IgnoreCase))
                            {
                                gpuName = line;
                                isAmd = true;
                                break;
                            }
                        }
                    }
                }
                catch { }
            }

            // 3. Fallback on Linux: lspci / sysfs DRM vendor IDs
            if (string.IsNullOrEmpty(gpuName) && OperatingSystem.IsLinux())
            {
                try
                {
                    var psi = new System.Diagnostics.ProcessStartInfo
                    {
                        FileName = "lspci",
                        RedirectStandardOutput = true,
                        UseShellExecute = false,
                        CreateNoWindow = true
                    };
                    using var p = System.Diagnostics.Process.Start(psi);
                    if (p != null)
                    {
                        string output = p.StandardOutput.ReadToEnd();
                        p.WaitForExit(1500);
                        foreach (var raw in output.Split(new[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries))
                        {
                            string line = raw.Trim();
                            if (!System.Text.RegularExpressions.Regex.IsMatch(line, @"\b(VGA|3D|Display)\b", System.Text.RegularExpressions.RegexOptions.IgnoreCase))
                                continue;
                            if (System.Text.RegularExpressions.Regex.IsMatch(line, @"NVIDIA|GeForce|RTX|GTX", System.Text.RegularExpressions.RegexOptions.IgnoreCase))
                            {
                                gpuName = line;
                                isNvidia = true;
                                isBlackwell = System.Text.RegularExpressions.Regex.IsMatch(line, @"RTX\s*50\d\d", System.Text.RegularExpressions.RegexOptions.IgnoreCase);
                                break;
                            }
                            else if (System.Text.RegularExpressions.Regex.IsMatch(line, @"AMD|Radeon|Advanced Micro Devices", System.Text.RegularExpressions.RegexOptions.IgnoreCase))
                            {
                                gpuName = line;
                                isAmd = true;
                                break;
                            }
                        }
                    }
                }
                catch { }

                if (string.IsNullOrEmpty(gpuName))
                {
                    try
                    {
                        foreach (string drmCard in System.IO.Directory.GetDirectories("/sys/class/drm", "card*"))
                        {
                            string vendorPath = System.IO.Path.Combine(drmCard, "device", "vendor");
                            if (!System.IO.File.Exists(vendorPath)) continue;
                            string vendor = System.IO.File.ReadAllText(vendorPath).Trim().ToLowerInvariant();
                            if (vendor == "0x1002")
                            {
                                gpuName = "AMD Radeon GPU (DRM)";
                                isAmd = true;
                                break;
                            }
                            if (vendor == "0x10de")
                            {
                                gpuName = "NVIDIA GPU (DRM)";
                                isNvidia = true;
                                break;
                            }
                        }
                    }
                    catch { }
                }
            }

            return (gpuName, computeCap, isBlackwell, isNvidia, isAmd);
        }

        private Border CreateOptionCard(string title, IBrush titleColor, string description, string? warningNote, Action onClick)
        {
            var border = new Border
            {
                Background = bgCard,
                BorderBrush = borderBrush,
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(6),
                Padding = new Thickness(14, 10, 14, 10),
                Margin = new Thickness(0, 4, 0, 6),
                Cursor = new Cursor(StandardCursorType.Hand)
            };

            var stack = new StackPanel();

            var lblTitle = new TextBlock
            {
                Text = title,
                FontSize = 14,
                FontWeight = FontWeight.Bold,
                Foreground = titleColor
            };
            stack.Children.Add(lblTitle);

            var lblDesc = new TextBlock
            {
                Text = description,
                FontSize = 12,
                Foreground = textLight,
                TextWrapping = TextWrapping.Wrap,
                Margin = new Thickness(0, 4, 0, 0)
            };
            stack.Children.Add(lblDesc);

            if (!string.IsNullOrEmpty(warningNote))
            {
                var lblWarn = new TextBlock
                {
                    Text = warningNote,
                    FontSize = 11.5,
                    FontStyle = FontStyle.Italic,
                    Foreground = amberWarn,
                    TextWrapping = TextWrapping.Wrap,
                    Margin = new Thickness(0, 4, 0, 0)
                };
                stack.Children.Add(lblWarn);
            }

            border.Child = stack;

            border.PointerEntered += (s, e) => border.Background = bgCardHover;
            border.PointerExited += (s, e) => border.Background = bgCard;
            border.PointerPressed += (s, e) => onClick();

            return border;
        }

        private void SelectAndClose(string mode)
        {
            SelectedMode = mode;
            Close();
        }
    }
}
