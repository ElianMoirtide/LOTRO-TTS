using System;
using System.Collections.Generic;
using System.Text.Json;

namespace LotroTtsGui
{
    public sealed class OverlayConfig
    {
        public static readonly string[] SubtitleStyles = { "karaoke", "rolling_fade", "instant" };
        public static readonly string[] LayoutModes = { "card", "cinema" };

        public bool Enabled { get; set; } = true;
        public string LayoutMode { get; set; } = "card"; // "card" (top compact card) or "cinema" (bottom film subtitles)
        public int X { get; set; } = 24;
        public int Y { get; set; } = 24;
        public int Width { get; set; } = 420;
        public bool Locked { get; set; } = false;
        public bool ShowSubtitles { get; set; } = true;
        public bool ShowPortrait { get; set; } = true;
        public bool ShowQueue { get; set; } = true;
        public int PortraitSize { get; set; } = 56;
        public int FontTitle { get; set; } = 14;
        public int FontNpc { get; set; } = 12;
        public int FontSubtitle { get; set; } = 16;
        public int FontQueue { get; set; } = 11;
        public int SubtitleMaxLines { get; set; } = 3;
        public int QueueMaxItems { get; set; } = 4;
        public string SubtitleStyle { get; set; } = "karaoke";
        public int OpacityPercent { get; set; } = 90;

        // Classic bottom-screen Cinema subtitle settings (independent of Card placement)
        public int CinemaWidth { get; set; } = 780;
        public int CinemaBottomOffset { get; set; } = 135; // clears LOTRO bottom action bar
        public int? CinemaX { get; set; } = null;          // null = auto centered horizontally
        public int? CinemaY { get; set; } = null;          // null = auto bottom-anchored via CinemaBottomOffset
        public int CinemaOpacityPercent { get; set; } = 92;
        public int CinemaFontSubtitle { get; set; } = 20;
        public int CinemaMaxLines { get; set; } = 2;
        public bool CinemaShowSpeaker { get; set; } = true;

        // Focus-guarded hotkeys (defaults avoid AMD Adrenalin Ctrl+Shift+O & Snipping Ctrl+Shift+S)
        public string SettingsHotkey { get; set; } = "ctrl+alt+o";
        public string StyleHotkey { get; set; } = "ctrl+alt+a";
        public string LockHotkey { get; set; } = "ctrl+alt+l";
        public string SubtitlesHotkey { get; set; } = "ctrl+alt+s";
        public string PortraitHotkey { get; set; } = "ctrl+alt+p";

        public bool IsCinema => string.Equals(LayoutMode, "cinema", StringComparison.OrdinalIgnoreCase);

        public void Clamp()
        {
            string lm = (LayoutMode ?? "card").Trim().ToLowerInvariant();
            LayoutMode = Array.IndexOf(LayoutModes, lm) >= 0 ? lm : "card";
            Width = Math.Clamp(Width, 280, 760);
            PortraitSize = Math.Clamp(PortraitSize, 36, 112);
            FontTitle = Math.Clamp(FontTitle, 10, 28);
            FontNpc = Math.Clamp(FontNpc, 9, 24);
            FontSubtitle = Math.Clamp(FontSubtitle, 10, 32);
            FontQueue = Math.Clamp(FontQueue, 8, 22);
            SubtitleMaxLines = Math.Clamp(SubtitleMaxLines, 1, 6);
            QueueMaxItems = Math.Clamp(QueueMaxItems, 1, 10);
            OpacityPercent = Math.Clamp(OpacityPercent, 55, 100);
            CinemaWidth = Math.Clamp(CinemaWidth, 460, 1400);
            CinemaBottomOffset = Math.Clamp(CinemaBottomOffset, 16, 500);
            CinemaOpacityPercent = Math.Clamp(CinemaOpacityPercent, 55, 100);
            CinemaFontSubtitle = Math.Clamp(CinemaFontSubtitle, 12, 36);
            CinemaMaxLines = Math.Clamp(CinemaMaxLines, 1, 5);
            string s = (SubtitleStyle ?? "karaoke").Trim().ToLowerInvariant();
            SubtitleStyle = Array.IndexOf(SubtitleStyles, s) >= 0 ? s : "karaoke";
        }

        public static string StyleDisplayLabel(string style) => style switch
        {
            "karaoke" => "Karaoke",
            "rolling_fade" => "Rolling Fade",
            "instant" => "Instant",
            _ => "Karaoke"
        };

        public static string LayoutDisplayLabel(string mode) => mode switch
        {
            "cinema" => "Bottom Subtitles",
            _ => "Compact Card"
        };

        public static OverlayConfig FromJsonElement(JsonElement el)
        {
            var cfg = new OverlayConfig();
            if (el.ValueKind != JsonValueKind.Object) return cfg;

            if (el.TryGetProperty("enabled", out var p) && (p.ValueKind == JsonValueKind.True || p.ValueKind == JsonValueKind.False))
                cfg.Enabled = p.GetBoolean();
            if (el.TryGetProperty("layout_mode", out p) && p.ValueKind == JsonValueKind.String)
                cfg.LayoutMode = p.GetString() ?? "card";
            if (el.TryGetProperty("x", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int x)) cfg.X = x;
            if (el.TryGetProperty("y", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int y)) cfg.Y = y;
            if (el.TryGetProperty("width", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int w)) cfg.Width = w;
            if (el.TryGetProperty("locked", out p) && (p.ValueKind == JsonValueKind.True || p.ValueKind == JsonValueKind.False))
                cfg.Locked = p.GetBoolean();
            if (el.TryGetProperty("show_subtitles", out p) && (p.ValueKind == JsonValueKind.True || p.ValueKind == JsonValueKind.False))
                cfg.ShowSubtitles = p.GetBoolean();
            if (el.TryGetProperty("show_portrait", out p) && (p.ValueKind == JsonValueKind.True || p.ValueKind == JsonValueKind.False))
                cfg.ShowPortrait = p.GetBoolean();
            if (el.TryGetProperty("show_queue", out p) && (p.ValueKind == JsonValueKind.True || p.ValueKind == JsonValueKind.False))
                cfg.ShowQueue = p.GetBoolean();
            if (el.TryGetProperty("portrait_size", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int ps)) cfg.PortraitSize = ps;
            if (el.TryGetProperty("font_title", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int ft)) cfg.FontTitle = ft;
            if (el.TryGetProperty("font_npc", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int fn)) cfg.FontNpc = fn;
            if (el.TryGetProperty("font_subtitle", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int fs)) cfg.FontSubtitle = fs;
            if (el.TryGetProperty("font_queue", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int fq)) cfg.FontQueue = fq;
            if (el.TryGetProperty("subtitle_max_lines", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int sml)) cfg.SubtitleMaxLines = sml;
            if (el.TryGetProperty("queue_max_items", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int qmi)) cfg.QueueMaxItems = qmi;
            if (el.TryGetProperty("subtitle_style", out p) && p.ValueKind == JsonValueKind.String)
                cfg.SubtitleStyle = p.GetString() ?? "karaoke";
            if (el.TryGetProperty("opacity_percent", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int op)) cfg.OpacityPercent = op;

            if (el.TryGetProperty("cinema_width", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int cw)) cfg.CinemaWidth = cw;
            if (el.TryGetProperty("cinema_bottom_offset", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int cbo)) cfg.CinemaBottomOffset = cbo;
            if (el.TryGetProperty("cinema_x", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int cx)) cfg.CinemaX = cx;
            if (el.TryGetProperty("cinema_y", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int cy)) cfg.CinemaY = cy;
            if (el.TryGetProperty("cinema_opacity_percent", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int cop)) cfg.CinemaOpacityPercent = cop;
            if (el.TryGetProperty("cinema_font_subtitle", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int cfs)) cfg.CinemaFontSubtitle = cfs;
            if (el.TryGetProperty("cinema_max_lines", out p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int cml)) cfg.CinemaMaxLines = cml;
            if (el.TryGetProperty("cinema_show_speaker", out p) && (p.ValueKind == JsonValueKind.True || p.ValueKind == JsonValueKind.False))
                cfg.CinemaShowSpeaker = p.GetBoolean();

            if (el.TryGetProperty("settings_hotkey", out p) && p.ValueKind == JsonValueKind.String)
                cfg.SettingsHotkey = (p.GetString() ?? "").Trim().ToLowerInvariant();
            if (el.TryGetProperty("style_hotkey", out p) && p.ValueKind == JsonValueKind.String)
                cfg.StyleHotkey = (p.GetString() ?? "").Trim().ToLowerInvariant();
            if (el.TryGetProperty("lock_hotkey", out p) && p.ValueKind == JsonValueKind.String)
                cfg.LockHotkey = (p.GetString() ?? "").Trim().ToLowerInvariant();
            if (el.TryGetProperty("subtitles_hotkey", out p) && p.ValueKind == JsonValueKind.String)
                cfg.SubtitlesHotkey = (p.GetString() ?? "").Trim().ToLowerInvariant();
            if (el.TryGetProperty("portrait_hotkey", out p) && p.ValueKind == JsonValueKind.String)
                cfg.PortraitHotkey = (p.GetString() ?? "").Trim().ToLowerInvariant();

            cfg.Clamp();
            return cfg;
        }

        public Dictionary<string, object?> ToDictionary()
        {
            Clamp();
            return new Dictionary<string, object?>
            {
                ["enabled"] = Enabled,
                ["layout_mode"] = LayoutMode,
                ["x"] = X,
                ["y"] = Y,
                ["width"] = Width,
                ["locked"] = Locked,
                ["show_subtitles"] = ShowSubtitles,
                ["show_portrait"] = ShowPortrait,
                ["show_queue"] = ShowQueue,
                ["portrait_size"] = PortraitSize,
                ["font_title"] = FontTitle,
                ["font_npc"] = FontNpc,
                ["font_subtitle"] = FontSubtitle,
                ["font_queue"] = FontQueue,
                ["subtitle_max_lines"] = SubtitleMaxLines,
                ["queue_max_items"] = QueueMaxItems,
                ["subtitle_style"] = SubtitleStyle,
                ["opacity_percent"] = OpacityPercent,
                ["cinema_width"] = CinemaWidth,
                ["cinema_bottom_offset"] = CinemaBottomOffset,
                ["cinema_x"] = CinemaX,
                ["cinema_y"] = CinemaY,
                ["cinema_opacity_percent"] = CinemaOpacityPercent,
                ["cinema_font_subtitle"] = CinemaFontSubtitle,
                ["cinema_max_lines"] = CinemaMaxLines,
                ["cinema_show_speaker"] = CinemaShowSpeaker,
                ["settings_hotkey"] = SettingsHotkey,
                ["style_hotkey"] = StyleHotkey,
                ["lock_hotkey"] = LockHotkey,
                ["subtitles_hotkey"] = SubtitlesHotkey,
                ["portrait_hotkey"] = PortraitHotkey,
            };
        }
    }
}
