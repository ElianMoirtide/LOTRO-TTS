using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Threading;

namespace LotroTtsGui
{
    public sealed class SubtitleEntry
    {
        public double StartSec { get; set; }
        public double DurationSec { get; set; }
        public string Text { get; set; } = "";
        public bool IsNarration { get; set; }
    }

    public sealed class OverlayQueueItem
    {
        public string Title { get; set; } = "";
        public string Npc { get; set; } = "";
    }

    /// <summary>
    /// GPU-accelerated Skia subtitle renderer supporting continuous scrolling Karaoke,
    /// Rolling Fade, and Instant modes with punctuation-weighted cadence and italic narrator styling.
    /// </summary>
    internal sealed class KaraokeSubtitleCanvas : Control
    {
        private static readonly (string Text, double Dur, bool Narr)[] PreviewSamples =
        {
            ("For three generations the Deep-tunnels stayed silent, until smoke rose beneath the Stone-gate.", 4.6, false),
            ("He glances nervously toward the shadowed archway.", 2.8, true),
            ("Take up your blade, gather the elders, and drive their vanguard from the woods!", 4.2, false),
        };

        private static readonly Color ActiveSpeechRgb = Color.FromRgb(246, 242, 232);
        private static readonly Color ActiveNarrRgb = Color.FromRgb(226, 210, 172);
        private static readonly Color FutureRgb = Color.FromRgb(152, 148, 138);

        private string subtitleStyle = "karaoke";
        private double fontSize = 16;
        private int maxLines = 3;
        private bool centerText;

        private readonly List<SubtitleEntry> schedule = new();
        private double schedStartSec;
        private string activeText = "";
        private string activeNext = "";
        private double activeDur;
        private double activeLeadPad;
        private double activeStartSec;
        private bool activeNarr;

        private readonly List<string> paraSentences = new();
        private readonly List<bool> paraNarrFlags = new();
        private string paraFullText = "";
        private readonly List<(int Start, int End, bool Narr)> paraSpans = new();
        private int activeSentIdx;

        private bool previewMode;
        private int previewLastIdx = -1;

        private double scrollPx;
        private double lastScrollTickSec = NowSec();

        private string cachedWrapKey = "";
        private List<(int Start, int End, string LineText)> cachedWrapLines = new();
        private string cachedWeightText = "";
        private double[] cachedCumWeights = Array.Empty<double>();
        private double cachedTotalWeight = 1.0;

        public bool IsAnimatingOrScrolling { get; private set; }
        public bool HasContent { get; private set; }
        private double desiredHeight;

        public KaraokeSubtitleCanvas()
        {
            Height = 0;
        }

        protected override Size MeasureOverride(Size availableSize)
        {
            double w = !double.IsNaN(Width) && Width > 0
                ? Width
                : (!double.IsInfinity(availableSize.Width) && availableSize.Width > 0 ? availableSize.Width : 396);
            double h = Math.Max(0.0, desiredHeight);
            return new Size(w, h);
        }

        private static double NowSec() => Stopwatch.GetTimestamp() / (double)Stopwatch.Frequency;

        public void ApplyAppearance(string style, int fontPt, int maxVisibleLines, bool isPreview, bool centered = false)
        {
            subtitleStyle = string.IsNullOrWhiteSpace(style) ? "karaoke" : style;
            fontSize = Math.Clamp(fontPt, 10, 36);
            maxLines = Math.Clamp(maxVisibleLines, 1, 6);
            centerText = centered;
            bool prevChanged = previewMode != isPreview;
            previewMode = isPreview;
            if (prevChanged && isPreview)
            {
                scrollPx = 0;
                previewLastIdx = -1;
            }
            cachedWrapKey = "";
            UpdateDesiredHeight(NowSec(), updateScroll: false);
            InvalidateMeasure();
            InvalidateVisual();
        }

        public void SetSchedule(List<SubtitleEntry> entries)
        {
            schedule.Clear();
            if (entries != null)
            {
                entries.Sort((a, b) => a.StartSec.CompareTo(b.StartSec));
                schedule.AddRange(entries);
            }
            schedStartSec = NowSec();
            activeText = "";
            activeNext = "";
            activeDur = 0;
            activeLeadPad = 0;
            activeNarr = false;
            activeSentIdx = 0;

            var sents = new List<string>(schedule.Count);
            var narrs = new List<bool>(schedule.Count);
            foreach (var e in schedule)
            {
                sents.Add(e.Text);
                narrs.Add(e.IsNarration);
            }
            SetParagraphSentences(sents, narrs, resetScroll: true);
            UpdateDesiredHeight(NowSec(), updateScroll: false);
            InvalidateMeasure();
            InvalidateVisual();
        }

        public void SetStreamSentence(
            string text,
            double duration,
            double leadPad,
            string nextText,
            int index,
            List<string>? allSentences,
            bool isNarr,
            List<bool>? allNarr)
        {
            schedule.Clear();
            activeText = (text ?? "").Trim();
            activeNext = (nextText ?? "").Trim();
            activeDur = duration > 0 ? Math.Max(0.20, duration) : 0;
            activeLeadPad = Math.Max(0.0, leadPad);
            activeStartSec = NowSec();
            activeNarr = isNarr;

            if (allSentences != null && allSentences.Count > 0)
            {
                bool same = allSentences.Count == paraSentences.Count;
                if (same)
                {
                    for (int i = 0; i < allSentences.Count; i++)
                    {
                        if (!string.Equals((allSentences[i] ?? "").Trim(), paraSentences[i], StringComparison.Ordinal))
                        {
                            same = false;
                            break;
                        }
                    }
                }
                if (!same)
                {
                    var narrs = new List<bool>(allSentences.Count);
                    for (int i = 0; i < allSentences.Count; i++)
                        narrs.Add(allNarr != null && i < allNarr.Count && allNarr[i]);
                    SetParagraphSentences(allSentences, narrs, resetScroll: index == 0 || paraSentences.Count == 0);
                }
                activeSentIdx = Math.Clamp(index, 0, Math.Max(0, paraSpans.Count - 1));
            }
            else
            {
                var sents = new List<string>();
                var narrs = new List<bool>();
                if (!string.IsNullOrEmpty(activeText)) { sents.Add(activeText); narrs.Add(isNarr); }
                if (!string.IsNullOrEmpty(activeNext)) { sents.Add(activeNext); narrs.Add(false); }
                SetParagraphSentences(sents, narrs, resetScroll: index == 0 || paraSentences.Count == 0);
                activeSentIdx = 0;
            }
            UpdateDesiredHeight(NowSec(), updateScroll: false);
            InvalidateMeasure();
            InvalidateVisual();
        }

        public void SetPlainText(string text)
        {
            schedule.Clear();
            activeText = (text ?? "").Trim();
            activeNext = "";
            activeDur = 0;
            activeLeadPad = 0;
            activeNarr = false;
            activeStartSec = NowSec();
            activeSentIdx = 0;
            SetParagraphSentences(
                string.IsNullOrEmpty(activeText) ? new List<string>() : new List<string> { activeText },
                string.IsNullOrEmpty(activeText) ? new List<bool>() : new List<bool> { false },
                resetScroll: true);
            UpdateDesiredHeight(NowSec(), updateScroll: false);
            InvalidateMeasure();
            InvalidateVisual();
        }

        public void Clear()
        {
            schedule.Clear();
            activeText = "";
            activeNext = "";
            activeDur = 0;
            activeLeadPad = 0;
            activeNarr = false;
            paraSentences.Clear();
            paraNarrFlags.Clear();
            paraFullText = "";
            paraSpans.Clear();
            activeSentIdx = 0;
            scrollPx = 0;
            cachedWrapKey = "";
            cachedWrapLines.Clear();
            IsAnimatingOrScrolling = false;
            UpdateDesiredHeight(NowSec(), updateScroll: false);
            InvalidateMeasure();
            InvalidateVisual();
        }

        public bool Tick()
        {
            double now = NowSec();
            UpdateDesiredHeight(now, updateScroll: false);
            if (HasContent)
                InvalidateVisual();
            return IsAnimatingOrScrolling;
        }

        private void SetParagraphSentences(List<string> sentences, List<bool> narrFlags, bool resetScroll)
        {
            paraSentences.Clear();
            paraNarrFlags.Clear();
            paraSpans.Clear();
            var sb = new StringBuilder();
            int cursor = 0;
            for (int i = 0; i < sentences.Count; i++)
            {
                string s = (sentences[i] ?? "").Trim();
                bool nr = i < narrFlags.Count && narrFlags[i];
                paraSentences.Add(s);
                paraNarrFlags.Add(nr);
                if (string.IsNullOrEmpty(s))
                {
                    paraSpans.Add((cursor, cursor, nr));
                    continue;
                }
                if (sb.Length > 0)
                {
                    sb.Append(' ');
                    cursor++;
                }
                int start = cursor;
                sb.Append(s);
                cursor += s.Length;
                paraSpans.Add((start, cursor, nr));
            }
            paraFullText = sb.ToString();
            cachedWrapKey = "";
            if (resetScroll)
            {
                scrollPx = 0;
                lastScrollTickSec = NowSec();
            }
        }

        private static (double[] Cum, double Total) ComputeCharWeights(string text)
        {
            int n = text.Length;
            if (n == 0) return (Array.Empty<double>(), 1.0);
            var cum = new double[n];
            double acc = 0.0;
            for (int i = 0; i < n; i++)
            {
                char ch = text[i];
                char nxt = (i + 1 < n) ? text[i + 1] : ' ';
                double w = 1.0;
                if ((ch == '.' || ch == '!' || ch == '?') && (nxt == ' ' || nxt == '\'' || nxt == '"' || nxt == ')' || nxt == ']'))
                    w = 6.0;
                else if (ch == ';' || ch == ':')
                    w = 4.0;
                else if (ch == ',' || ch == '-' || ch == '–' || ch == '—')
                    w = 2.8;
                else if (ch == ' ')
                    w = 0.55;
                acc += w;
                cum[i] = acc;
            }
            return (cum, Math.Max(acc, 1.0));
        }

        private double RevealPosForElapsed(string text, double elapsed, double duration)
        {
            if (string.IsNullOrEmpty(text)) return 0.0;
            if (duration <= 0.0) return text.Length + 3.5;
            double revealDur = Math.Max(0.20, duration * 0.90);
            double tailDur = Math.Max(0.06, duration * 0.06);
            if (elapsed >= revealDur + tailDur) return text.Length + 3.5;
            if (elapsed >= revealDur) return text.Length + 3.0 * ((elapsed - revealDur) / tailDur);
            if (elapsed <= 0.0) return 0.0;

            if (!string.Equals(cachedWeightText, text, StringComparison.Ordinal))
            {
                cachedWeightText = text;
                (cachedCumWeights, cachedTotalWeight) = ComputeCharWeights(text);
            }
            double targetW = cachedTotalWeight * (elapsed / revealDur);
            double prevW = 0.0;
            for (int i = 0; i < cachedCumWeights.Length; i++)
            {
                double cw = cachedCumWeights[i];
                if (targetW <= cw)
                {
                    double span = Math.Max(1e-6, cw - prevW);
                    return i + (targetW - prevW) / span;
                }
                prevW = cw;
            }
            return text.Length;
        }

        private (string CurText, string NextText, string FullText, List<(int Start, int End, bool Narr)> Spans,
                 int SentIdx, double LocalElapsed, double Dur, bool CurNarr, bool Anim)
            ResolveTimeline(double now)
        {
            if (schedule.Count > 0)
            {
                double elapsedTotal = Math.Max(0.0, now - schedStartSec);
                int curIdx = 0;
                for (int i = 0; i < schedule.Count; i++)
                {
                    if (elapsedTotal >= schedule[i].StartSec) curIdx = i;
                    else break;
                }
                var cur = schedule[curIdx];
                string nxt = (curIdx + 1 < schedule.Count) ? schedule[curIdx + 1].Text : "";
                double localElapsed = Math.Max(0.0, elapsedTotal - cur.StartSec);
                double dur = cur.DurationSec;
                bool hasUpcoming = (curIdx + 1) < schedule.Count;
                bool anim = hasUpcoming || (subtitleStyle != "instant" && dur > 0 && localElapsed < dur * 1.02);
                string ft = string.IsNullOrEmpty(paraFullText) ? cur.Text : paraFullText;
                var spans = paraSpans.Count > 0 ? paraSpans : new List<(int, int, bool)> { (0, ft.Length, cur.IsNarration) };
                int sIdx = Math.Clamp(curIdx, 0, spans.Count - 1);
                return (cur.Text, nxt, ft, spans, sIdx, localElapsed, dur, cur.IsNarration, anim);
            }

            if (!string.IsNullOrEmpty(activeText))
            {
                double localElapsed = Math.Max(0.0, now - activeStartSec - activeLeadPad);
                double dur = activeDur;
                bool anim = subtitleStyle != "instant" && dur > 0 && localElapsed < dur * 1.02;
                string ft = string.IsNullOrEmpty(paraFullText) ? activeText : paraFullText;
                var spans = paraSpans.Count > 0 ? paraSpans : new List<(int, int, bool)> { (0, ft.Length, activeNarr) };
                int sIdx = Math.Clamp(activeSentIdx, 0, spans.Count - 1);
                return (activeText, activeNext, ft, spans, sIdx, localElapsed, dur, activeNarr, anim);
            }

            if (previewMode)
            {
                double cycle = 0.0;
                foreach (var p in PreviewSamples) cycle += p.Dur;
                double pos = now % cycle;
                double acc = 0.0;
                int curIdx = PreviewSamples.Length - 1;
                double localElapsed = 0.0;
                for (int i = 0; i < PreviewSamples.Length; i++)
                {
                    if (pos < acc + PreviewSamples[i].Dur || i == PreviewSamples.Length - 1)
                    {
                        curIdx = i;
                        localElapsed = Math.Max(0.0, pos - acc);
                        break;
                    }
                    acc += PreviewSamples[i].Dur;
                }
                if (curIdx == 0 && previewLastIdx > 0) scrollPx = 0;
                previewLastIdx = curIdx;

                var sb = new StringBuilder();
                var spans = new List<(int, int, bool)>(PreviewSamples.Length);
                int cursor = 0;
                for (int i = 0; i < PreviewSamples.Length; i++)
                {
                    if (i > 0) { sb.Append(' '); cursor++; }
                    int st = cursor;
                    sb.Append(PreviewSamples[i].Text);
                    cursor += PreviewSamples[i].Text.Length;
                    spans.Add((st, cursor, PreviewSamples[i].Narr));
                }
                var curP = PreviewSamples[curIdx];
                string nxtP = (curIdx + 1 < PreviewSamples.Length) ? PreviewSamples[curIdx + 1].Text : "";
                return (curP.Text, nxtP, sb.ToString(), spans, curIdx, localElapsed, curP.Dur, curP.Narr, subtitleStyle != "instant");
            }

            return ("", "", "", new List<(int, int, bool)>(), 0, 0, 0, false, false);
        }

        private Typeface GetTypeface(bool italic) =>
            new Typeface(FontFamily.Default, italic ? FontStyle.Italic : FontStyle.Normal, FontWeight.Normal);

        private double MeasureTextWidth(string text, Typeface tf)
        {
            if (string.IsNullOrEmpty(text)) return 0.0;
            var ft = new FormattedText(text, CultureInfo.CurrentCulture, FlowDirection.LeftToRight, tf, fontSize, Brushes.White);
            return ft.WidthIncludingTrailingWhitespace;
        }

        private List<(int Start, int End, string LineText)> WrapWithSpans(string text, double maxW, Typeface tf)
        {
            var lines = new List<(int, int, string)>();
            if (string.IsNullOrEmpty(text) || maxW <= 20) return lines;

            var tokens = new List<(int S, int E)>();
            int n = text.Length;
            int i = 0;
            while (i < n)
            {
                if (char.IsWhiteSpace(text[i])) { i++; continue; }
                int j = i;
                while (j < n && !char.IsWhiteSpace(text[j])) j++;
                tokens.Add((i, j));
                i = j;
            }
            if (tokens.Count == 0) return lines;

            int ls = tokens[0].S;
            int le = tokens[0].E;
            for (int t = 1; t < tokens.Count; t++)
            {
                var (ts, te) = tokens[t];
                string cand = text.Substring(ls, te - ls);
                if (MeasureTextWidth(cand, tf) <= maxW)
                {
                    le = te;
                }
                else
                {
                    lines.Add((ls, le, text.Substring(ls, le - ls)));
                    ls = ts;
                    le = te;
                }
            }
            lines.Add((ls, le, text.Substring(ls, le - ls)));
            return lines;
        }

        private List<(int Start, int End, string LineText)> GetWrappedParagraph(string fullText, double maxW)
        {
            int wKey = (int)Math.Round(maxW);
            string key = $"{wKey}|{fontSize:F1}|{fullText}";
            if (!string.Equals(cachedWrapKey, key, StringComparison.Ordinal))
            {
                cachedWrapKey = key;
                cachedWrapLines = WrapWithSpans(fullText, maxW, GetTypeface(false));
            }
            return cachedWrapLines;
        }

        private string Ellipsize(string text, double maxW, Typeface tf)
        {
            if (maxW <= 16 || MeasureTextWidth(text, tf) <= maxW) return text;
            if (text.Length <= 3) return text;
            int lo = 0, hi = text.Length;
            while (lo < hi)
            {
                int mid = (lo + hi + 1) / 2;
                string cand = text.Substring(0, mid).TrimEnd() + "...";
                if (MeasureTextWidth(cand, tf) <= maxW) lo = mid;
                else hi = mid - 1;
            }
            return lo > 0 ? text.Substring(0, lo).TrimEnd() + "..." : "...";
        }

        private double LineHeight => Math.Round(fontSize * 1.35);

        private void UpdateDesiredHeight(double now, bool updateScroll)
        {
            var (curT, nxtT, fullT, spans, sentIdx, localElapsed, dur, _, anim) = ResolveTimeline(now);
            HasContent = !string.IsNullOrEmpty(fullT) || !string.IsNullOrEmpty(curT);
            if (!HasContent)
            {
                IsAnimatingOrScrolling = false;
                desiredHeight = 0;
                if (double.IsNaN(Height) || Math.Abs(Height) > 0.5)
                {
                    Height = 0;
                    InvalidateMeasure();
                }
                return;
            }

            double availW = Bounds.Width > 40 ? Bounds.Width : (double.IsNaN(Width) ? 396 : Width);
            int visibleLines;
            bool isScrolling = false;

            if (subtitleStyle == "karaoke")
            {
                var allLines = GetWrappedParagraph(fullT, availW);
                visibleLines = Math.Min(allLines.Count, maxLines);
                if (allLines.Count > 0 && spans.Count > 0)
                {
                    var (sStart, sEnd, _) = spans[Math.Clamp(sentIdx, 0, spans.Count - 1)];
                    double localPos = RevealPosForElapsed(curT, localElapsed, dur);
                    double globalPos = Math.Min(sEnd + 3.5, sStart + localPos);
                    double clampedPos = Math.Min(globalPos, Math.Max(0, sEnd - 1));
                    int actLine = 0;
                    for (int li = 0; li < allLines.Count; li++)
                    {
                        if (allLines[li].Start <= clampedPos) actLine = li;
                        else break;
                    }
                    int vLines = Math.Min(allLines.Count, Math.Max(1, maxLines));
                    int maxTop = Math.Max(0, allLines.Count - vLines);
                    int targetTop = allLines.Count <= vLines ? 0 : (vLines == 1 ? Math.Min(actLine, maxTop) : Math.Clamp(actLine - Math.Max(0, vLines - 2), 0, maxTop));
                    double targetPx = targetTop * LineHeight;
                    double maxPx = maxTop * LineHeight;
                    double curScroll = Math.Clamp(scrollPx, 0.0, maxPx);
                    if (updateScroll)
                    {
                        double dt = Math.Clamp(now - lastScrollTickSec, 0.001, 0.1);
                        lastScrollTickSec = now;
                        double diff = targetPx - curScroll;
                        curScroll = Math.Abs(diff) < 0.4 ? targetPx : curScroll + diff * Math.Min(1.0, dt * 11.0);
                        scrollPx = curScroll;
                    }
                    isScrolling = Math.Abs(targetPx - curScroll) >= 0.4;
                }
            }
            else
            {
                var legacyLines = WrapWithSpans(curT, availW, GetTypeface(false));
                int shown = Math.Min(legacyLines.Count, maxLines);
                bool hasNextPreview = subtitleStyle == "rolling_fade" && !string.IsNullOrEmpty(nxtT);
                visibleLines = shown + (hasNextPreview ? 1 : 0);
            }

            IsAnimatingOrScrolling = anim || isScrolling;
            double desiredH = visibleLines > 0 ? visibleLines * LineHeight + 4 : 0;
            desiredHeight = desiredH;
            if (double.IsNaN(Height) || Math.Abs(Height - desiredH) > 0.5)
            {
                Height = desiredH;
                InvalidateMeasure();
            }
        }

        private void DrawShadowText(DrawingContext ctx, Point pt, string text, Typeface tf, Color color, byte shadowAlpha = 185)
        {
            if (string.IsNullOrEmpty(text) || color.A == 0) return;
            byte boostShadow = centerText ? (byte)Math.Min(240, shadowAlpha + 40) : shadowAlpha;
            byte sa = Math.Min(boostShadow, color.A);
            double off = centerText ? 1.4 : 1.0;
            if (sa > 0)
            {
                var shadowFt = new FormattedText(
                    text, CultureInfo.CurrentCulture, FlowDirection.LeftToRight, tf, fontSize,
                    new SolidColorBrush(Color.FromArgb(sa, 0, 0, 0)));
                ctx.DrawText(shadowFt, new Point(pt.X + off, pt.Y + off));
            }
            var mainFt = new FormattedText(
                text, CultureInfo.CurrentCulture, FlowDirection.LeftToRight, tf, fontSize,
                new SolidColorBrush(color));
            ctx.DrawText(mainFt, pt);
        }

        private void DrawAnimatedLine(
            DrawingContext ctx,
            double x,
            double y,
            int lineStart,
            string lineStr,
            Typeface tf,
            double revealPos,
            int curLen,
            int litUntil,
            byte baseAlpha,
            byte maxAlpha,
            Color activeRgb)
        {
            int n = lineStr.Length;
            if (n == 0) return;
            int lineEnd = lineStart + n;
            const double fadeChars = 3.0;

            if (lineStart >= curLen)
            {
                if (baseAlpha > 0)
                    DrawShadowText(ctx, new Point(x, y), lineStr, tf, Color.FromArgb(baseAlpha, FutureRgb.R, FutureRgb.G, FutureRgb.B), 24);
                return;
            }

            double rampLo = revealPos - fadeChars;
            if (lineEnd <= curLen && (lineEnd <= rampLo || lineEnd <= litUntil))
            {
                DrawShadowText(ctx, new Point(x, y), lineStr, tf, Color.FromArgb(maxAlpha, activeRgb.R, activeRgb.G, activeRgb.B), 195);
                return;
            }

            if (lineStart >= revealPos && lineStart >= litUntil)
            {
                if (baseAlpha > 0)
                    DrawShadowText(ctx, new Point(x, y), lineStr, tf, Color.FromArgb(baseAlpha, FutureRgb.R, FutureRgb.G, FutureRgb.B), 24);
                return;
            }

            int curPartEnd = Math.Min(n, Math.Max(0, curLen - lineStart));
            int litLocal = Math.Min(curPartEnd, Math.Max(0, litUntil - lineStart));
            int rampStart = Math.Max(litLocal, Math.Min(curPartEnd, (int)Math.Floor(rampLo - lineStart)));
            int rampEnd = Math.Max(rampStart, Math.Min(curPartEnd, (int)Math.Ceiling(revealPos - lineStart)));

            if (rampStart > 0)
            {
                string seg = lineStr.Substring(0, rampStart);
                DrawShadowText(ctx, new Point(x, y), seg, tf, Color.FromArgb(maxAlpha, activeRgb.R, activeRgb.G, activeRgb.B), 195);
            }

            for (int idx = rampStart; idx < rampEnd; idx++)
            {
                int gIdx = lineStart + idx;
                double frac = Math.Clamp((revealPos - gIdx) / fadeChars, 0.0, 1.0);
                byte a = (byte)Math.Round(baseAlpha + (maxAlpha - baseAlpha) * frac);
                if (a > 2)
                {
                    double px = x + (idx > 0 ? MeasureTextWidth(lineStr.Substring(0, idx), tf) : 0.0);
                    Color rgb = frac > 0.25 ? activeRgb : FutureRgb;
                    byte sa = (byte)Math.Min(a, Math.Round(24 + (195 - 24) * frac));
                    DrawShadowText(ctx, new Point(px, y), lineStr.Substring(idx, 1), tf, Color.FromArgb(a, rgb.R, rgb.G, rgb.B), sa);
                }
            }

            if (baseAlpha > 0 && rampEnd < n)
            {
                string tail = lineStr.Substring(rampEnd);
                double px = x + (rampEnd > 0 ? MeasureTextWidth(lineStr.Substring(0, rampEnd), tf) : 0.0);
                DrawShadowText(ctx, new Point(px, y), tail, tf, Color.FromArgb(baseAlpha, FutureRgb.R, FutureRgb.G, FutureRgb.B), 24);
            }
        }

        private static bool IsSpanNarration(int charIdx, List<(int Start, int End, bool Narr)> spans)
        {
            foreach (var (s, e, nr) in spans)
            {
                if (charIdx >= s && charIdx < e) return nr;
            }
            return false;
        }

        public override void Render(DrawingContext context)
        {
            base.Render(context);
            double now = NowSec();
            var (curT, nxtT, fullT, spans, sentIdx, localElapsed, dur, curNarr, _) = ResolveTimeline(now);
            if (string.IsNullOrEmpty(fullT) && string.IsNullOrEmpty(curT)) return;

            double availW = Bounds.Width;
            double viewH = Bounds.Height;
            if (availW <= 20 || viewH <= 4) return;

            using var clip = context.PushClip(new Rect(0, 0, availW, viewH));
            double lineH = LineHeight;

            if (subtitleStyle == "karaoke")
            {
                var allLines = GetWrappedParagraph(fullT, availW);
                if (allLines.Count == 0 || spans.Count == 0) return;

                var (sStart, sEnd, _) = spans[Math.Clamp(sentIdx, 0, spans.Count - 1)];
                double localPos = RevealPosForElapsed(curT, localElapsed, dur);
                double globalPos = Math.Min(sEnd + 3.5, sStart + localPos);
                double clampedPos = Math.Min(globalPos, Math.Max(0, sEnd - 1));

                int actLine = 0;
                for (int li = 0; li < allLines.Count; li++)
                {
                    if (allLines[li].Start <= clampedPos) actLine = li;
                    else break;
                }
                int vLines = Math.Min(allLines.Count, Math.Max(1, maxLines));
                int maxTop = Math.Max(0, allLines.Count - vLines);
                int targetTop = allLines.Count <= vLines ? 0 : (vLines == 1 ? Math.Min(actLine, maxTop) : Math.Clamp(actLine - Math.Max(0, vLines - 2), 0, maxTop));
                double targetPx = targetTop * lineH;
                double maxPx = maxTop * lineH;
                double curScroll = Math.Clamp(scrollPx, 0.0, maxPx);
                double dt = Math.Clamp(now - lastScrollTickSec, 0.001, 0.1);
                lastScrollTickSec = now;
                double diff = targetPx - curScroll;
                curScroll = Math.Abs(diff) < 0.4 ? targetPx : curScroll + diff * Math.Min(1.0, dt * 11.0);
                scrollPx = curScroll;

                for (int li = 0; li < allLines.Count; li++)
                {
                    var (ls, _, lstr) = allLines[li];
                    double ly = li * lineH - curScroll;
                    if (ly + lineH < -2 || ly > viewH) continue;
                    bool lineNarr = IsSpanNarration(ls, spans);
                    var tf = GetTypeface(lineNarr);
                    double lx = centerText ? Math.Max(0.0, (availW - MeasureTextWidth(lstr, tf)) / 2.0) : 0.0;
                    Color activeRgb = lineNarr ? ActiveNarrRgb : ActiveSpeechRgb;
                    DrawAnimatedLine(context, lx, ly, ls, lstr, tf, globalPos, sEnd, sStart, 56, 252, activeRgb);
                }
            }
            else if (subtitleStyle == "instant")
            {
                var tf = GetTypeface(curNarr);
                Color rgb = curNarr ? ActiveNarrRgb : ActiveSpeechRgb;
                var lines = WrapWithSpans(curT, availW, tf);
                int count = Math.Min(lines.Count, maxLines);
                for (int i = 0; i < count; i++)
                {
                    string lstr = lines[i].LineText;
                    double lx = centerText ? Math.Max(0.0, (availW - MeasureTextWidth(lstr, tf)) / 2.0) : 0.0;
                    DrawShadowText(context, new Point(lx, i * lineH), lstr, tf, Color.FromArgb(250, rgb.R, rgb.G, rgb.B), 190);
                }
            }
            else // rolling_fade
            {
                var tf = GetTypeface(curNarr);
                Color rgb = curNarr ? ActiveNarrRgb : ActiveSpeechRgb;
                var lines = WrapWithSpans(curT, availW, tf);
                int count = Math.Min(lines.Count, maxLines);
                double rpos = RevealPosForElapsed(curT, localElapsed, dur);
                int topLine = 0;
                if (lines.Count > count && count > 0)
                {
                    int actLine = 0;
                    for (int li = 0; li < lines.Count; li++)
                    {
                        if (lines[li].Start <= rpos) actLine = li;
                        else break;
                    }
                    topLine = Math.Clamp(actLine - Math.Max(0, count - 1), 0, lines.Count - count);
                }
                for (int i = 0; i < count; i++)
                {
                    var (ls, _, lstr) = lines[topLine + i];
                    double lx = centerText ? Math.Max(0.0, (availW - MeasureTextWidth(lstr, tf)) / 2.0) : 0.0;
                    DrawAnimatedLine(context, lx, i * lineH, ls, lstr, tf, rpos, curT.Length, 0, 0, 250, rgb);
                }
                if (!string.IsNullOrEmpty(nxtT))
                {
                    var ntf = GetTypeface(false);
                    string prevLine = Ellipsize(nxtT, availW, ntf);
                    double lx = centerText ? Math.Max(0.0, (availW - MeasureTextWidth(prevLine, ntf)) / 2.0) : 0.0;
                    DrawShadowText(context, new Point(lx, count * lineH), prevLine, ntf, Color.FromArgb(62, FutureRgb.R, FutureRgb.G, FutureRgb.B), 20);
                }
            }
        }
    }

    /// <summary>
    /// Cross-platform Avalonia always-on-top borderless overlay for LOTRO-TTS
    /// (Quest Title, NPC Portrait, Karaoke/Rolling-Fade/Instant Subtitles, Queue, Toasts, Settings Drawer).
    /// Non-focus-stealing (WS_EX_NOACTIVATE) and click-through capable (WS_EX_TRANSPARENT) on Windows.
    /// </summary>
    public sealed class OverlayWindow : Window
    {
        private const int GWL_EXSTYLE = -20;
        private const long WS_EX_TRANSPARENT = 0x00000020L;
        private const long WS_EX_TOPMOST = 0x00000008L;
        private const long WS_EX_TOOLWINDOW = 0x00000080L;
        private const long WS_EX_NOACTIVATE = 0x08000000L;
        private static readonly IntPtr HWND_TOPMOST = new IntPtr(-1);
        private const uint SWP_NOMOVE = 0x0002;
        private const uint SWP_NOSIZE = 0x0001;
        private const uint SWP_NOACTIVATE = 0x0010;
        private const uint SWP_FRAMECHANGED = 0x0020;

        [DllImport("user32.dll", EntryPoint = "GetWindowLongPtrW", SetLastError = true)]
        private static extern nint GetWindowLongPtr64(IntPtr hWnd, int nIndex);

        [DllImport("user32.dll", EntryPoint = "SetWindowLongPtrW", SetLastError = true)]
        private static extern nint SetWindowLongPtr64(IntPtr hWnd, int nIndex, nint dwNewLong);

        [DllImport("user32.dll", SetLastError = true)]
        private static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);

        private static readonly Dictionary<string, (Color Bg, Color Fg, string Code)> RaceMonograms = new(StringComparer.OrdinalIgnoreCase)
        {
            ["dwarf"] = (Color.FromRgb(84, 58, 40), Color.FromRgb(235, 198, 120), "DW"),
            ["elf"] = (Color.FromRgb(42, 74, 68), Color.FromRgb(188, 232, 210), "EL"),
            ["hobbit"] = (Color.FromRgb(72, 82, 42), Color.FromRgb(228, 224, 152), "HB"),
            ["man"] = (Color.FromRgb(52, 66, 92), Color.FromRgb(210, 224, 245), "MN"),
            ["beorning"] = (Color.FromRgb(88, 56, 36), Color.FromRgb(235, 200, 148), "BN"),
            ["wizard"] = (Color.FromRgb(64, 54, 96), Color.FromRgb(220, 205, 250), "WZ"),
            ["orc"] = (Color.FromRgb(68, 44, 42), Color.FromRgb(228, 154, 148), "OR"),
            ["troll"] = (Color.FromRgb(68, 52, 44), Color.FromRgb(216, 178, 148), "TR"),
            ["ent"] = (Color.FromRgb(44, 66, 44), Color.FromRgb(186, 224, 168), "EN"),
            ["dead"] = (Color.FromRgb(46, 54, 64), Color.FromRgb(178, 206, 224), "DD"),
            ["narrator"] = (Color.FromRgb(56, 52, 46), Color.FromRgb(222, 198, 134), "NR"),
        };

        private readonly string baseDir;
        private readonly string portraitsDir;
        private readonly string placeholdersDir;
        private readonly OverlayConfig cfg;
        private readonly Action onConfigChanged;

        // Visuals
        private Border cardBorder = null!;
        private Grid headerGrid = null!;
        private Border portraitHost = null!;
        private Image portraitImage = null!;
        private TextBlock portraitMonogram = null!;
        private StackPanel cardTitleStack = null!;
        private TextBlock lblQuestTitle = null!;
        private TextBlock lblNpcName = null!;
        private TextBlock lblCinemaSpeaker = null!;
        private Button btnCog = null!;

        private Border subDivider = null!;
        private KaraokeSubtitleCanvas subtitleCanvas = null!;

        private Border queueSection = null!;
        private TextBlock lblQueueHeader = null!;
        private StackPanel queueItemsPanel = null!;
        private TextBlock lblCinemaQueueHint = null!;

        private Border toastBorder = null!;
        private TextBlock lblToast = null!;

        private Border settingsDrawer = null!;
        private Grid rowTitleSize = null!, rowNpcSize = null!, rowQueueSize = null!, rowPortraitSize = null!, rowBottomOffset = null!;
        private TextBlock valWidth = null!, valTitle = null!, valNpc = null!, valSub = null!,
                          valQueue = null!, valLines = null!, valPortrait = null!, valOpacity = null!, valBottomOffset = null!;
        private Button btnLayoutMode = null!, btnStyle = null!, btnToggleSubs = null!, btnTogglePortrait = null!,
                       btnToggleQueue = null!, btnToggleLock = null!, btnSnapBottomCenter = null!;
        private string lastAppliedLayoutMode = "";

        // State
        private string nowPlayingTitle = "";
        private string nowPlayingNpc = "";
        private int? nowPlayingNpcId;
        private string nowPlayingCategory = "";
        private readonly List<OverlayQueueItem> queueItems = new();
        private bool settingsOpen;
        private string toastText = "";
        private bool toastIsError;
        private DateTime toastUntilUtc = DateTime.MinValue;

        private readonly Dictionary<string, Bitmap?> bitmapCache = new(StringComparer.OrdinalIgnoreCase);
        private readonly DispatcherTimer animTimer;
        private bool isDragging;
        private PixelPoint dragStartScreen;
        private PixelPoint dragStartWinPos;
        private bool hasPositioned;
        private bool isDisposed;

        public OverlayWindow(string baseDir, OverlayConfig config, Action onConfigChanged)
        {
            this.baseDir = baseDir;
            this.portraitsDir = Path.Combine(baseDir, "cache", "portraits");
            this.placeholdersDir = Path.Combine(portraitsDir, "placeholders");
            this.cfg = config;
            this.onConfigChanged = onConfigChanged;

            Title = "LOTRO-TTS Overlay";
            WindowDecorations = WindowDecorations.None;
            TransparencyLevelHint = new[] { WindowTransparencyLevel.Transparent };
            Background = Brushes.Transparent;
            Topmost = true;
            ShowInTaskbar = false;
            ShowActivated = false;
            CanResize = false;
            SizeToContent = SizeToContent.Height;
            Width = cfg.IsCinema ? cfg.CinemaWidth : cfg.Width;

            BuildUi();

            Opened += (_, _) =>
            {
                ApplyWin32OverlayStyles();
                if (!hasPositioned)
                {
                    hasPositioned = true;
                    ApplyCurrentPosition();
                }
            };

            PropertyChanged += (_, e) =>
            {
                if (!isDragging && IsVisible && cfg.IsCinema && !cfg.CinemaX.HasValue && !cfg.CinemaY.HasValue &&
                    (e.Property.Name == nameof(Bounds) || e.Property.Name == nameof(ClientSize)))
                {
                    ApplyCurrentPosition();
                }
            };

            Closing += (_, e) =>
            {
                if (!isDisposed)
                {
                    e.Cancel = true;
                    settingsOpen = false;
                    Hide();
                }
            };

            animTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(33) };
            animTimer.Tick += OnAnimationTick;
        }

        public bool IsSettingsOpen => settingsOpen;

        public void ForceClose()
        {
            isDisposed = true;
            animTimer.Stop();
            foreach (var bmp in bitmapCache.Values)
            {
                try { bmp?.Dispose(); } catch { }
            }
            bitmapCache.Clear();
            Close();
        }

        private void BuildUi()
        {
            cardBorder = new Border
            {
                CornerRadius = new CornerRadius(10),
                BorderBrush = new SolidColorBrush(Color.FromArgb(205, 176, 142, 72)),
                BorderThickness = new Thickness(1),
                Padding = new Thickness(12, 10, 12, 10),
                HorizontalAlignment = HorizontalAlignment.Stretch
            };

            cardBorder.PointerPressed += OnCardPointerPressed;
            cardBorder.PointerMoved += OnCardPointerMoved;
            cardBorder.PointerReleased += OnCardPointerReleased;

            var mainStack = new StackPanel { Spacing = 6 };

            // Header row: Portrait + Title/NPC + inline Settings cog
            headerGrid = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto")
            };

            portraitHost = new Border
            {
                Width = cfg.PortraitSize,
                Height = cfg.PortraitSize,
                CornerRadius = new CornerRadius(6),
                BorderBrush = new SolidColorBrush(Color.FromArgb(232, 192, 158, 86)),
                BorderThickness = new Thickness(1.5),
                ClipToBounds = true,
                Margin = new Thickness(0, 0, 10, 0),
                VerticalAlignment = VerticalAlignment.Top
            };
            var pGrid = new Grid();
            portraitImage = new Image { Stretch = Stretch.UniformToFill, IsVisible = false };
            portraitMonogram = new TextBlock
            {
                HorizontalAlignment = HorizontalAlignment.Center,
                VerticalAlignment = VerticalAlignment.Center,
                FontWeight = FontWeight.Bold
            };
            pGrid.Children.Add(portraitImage);
            pGrid.Children.Add(portraitMonogram);
            portraitHost.Child = pGrid;
            Grid.SetColumn(portraitHost, 0);
            headerGrid.Children.Add(portraitHost);

            cardTitleStack = new StackPanel { Spacing = 2, VerticalAlignment = VerticalAlignment.Center };
            lblQuestTitle = new TextBlock
            {
                Foreground = new SolidColorBrush(Color.FromArgb(250, 245, 214, 134)),
                FontWeight = FontWeight.Bold,
                TextWrapping = TextWrapping.Wrap,
                MaxLines = 2,
                TextTrimming = TextTrimming.CharacterEllipsis
            };
            lblNpcName = new TextBlock
            {
                Foreground = new SolidColorBrush(Color.FromArgb(238, 186, 180, 166)),
                FontStyle = FontStyle.Italic,
                TextTrimming = TextTrimming.CharacterEllipsis
            };
            cardTitleStack.Children.Add(lblQuestTitle);
            cardTitleStack.Children.Add(lblNpcName);
            Grid.SetColumn(cardTitleStack, 1);
            headerGrid.Children.Add(cardTitleStack);

            lblCinemaSpeaker = new TextBlock
            {
                FontSize = 12.5,
                FontWeight = FontWeight.SemiBold,
                Foreground = new SolidColorBrush(Color.FromArgb(245, 238, 206, 128)),
                HorizontalAlignment = HorizontalAlignment.Center,
                VerticalAlignment = VerticalAlignment.Center,
                TextTrimming = TextTrimming.CharacterEllipsis,
                Margin = new Thickness(26, 0, 0, 0), // balances 24px cog on right so text stays truly centered
                IsVisible = false
            };
            Grid.SetColumn(lblCinemaSpeaker, 1);
            headerGrid.Children.Add(lblCinemaSpeaker);

            btnCog = new Button
            {
                Content = "⚙",
                Width = 24,
                Height = 24,
                Padding = new Thickness(0),
                FontSize = 13,
                HorizontalContentAlignment = HorizontalAlignment.Center,
                VerticalContentAlignment = VerticalAlignment.Center,
                VerticalAlignment = VerticalAlignment.Top,
                Margin = new Thickness(6, 0, 0, 0),
                CornerRadius = new CornerRadius(5),
                Background = new SolidColorBrush(Color.FromArgb(228, 34, 32, 30)),
                BorderBrush = new SolidColorBrush(Color.FromArgb(180, 148, 128, 86)),
                BorderThickness = new Thickness(1),
                Foreground = new SolidColorBrush(Color.FromArgb(240, 218, 200, 152)),
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            ToolTip.SetTip(btnCog, "Overlay Settings");
            btnCog.Click += (_, _) => ToggleSettings();
            Grid.SetColumn(btnCog, 2);
            headerGrid.Children.Add(btnCog);

            mainStack.Children.Add(headerGrid);

            // Subtitle divider & Karaoke Skia Canvas
            subDivider = new Border
            {
                Height = 1,
                Background = new SolidColorBrush(Color.FromArgb(110, 96, 84, 62)),
                IsVisible = false
            };
            mainStack.Children.Add(subDivider);

            subtitleCanvas = new KaraokeSubtitleCanvas
            {
                HorizontalAlignment = HorizontalAlignment.Stretch,
                ClipToBounds = true,
                IsVisible = false
            };
            mainStack.Children.Add(subtitleCanvas);

            // Queue section
            queueSection = new Border
            {
                BorderBrush = new SolidColorBrush(Color.FromArgb(100, 96, 84, 62)),
                BorderThickness = new Thickness(0, 1, 0, 0),
                Padding = new Thickness(0, 5, 0, 0),
                IsVisible = false
            };
            var qStack = new StackPanel { Spacing = 2 };
            lblQueueHeader = new TextBlock
            {
                FontSize = 10.5,
                FontWeight = FontWeight.Bold,
                Foreground = new SolidColorBrush(Color.FromArgb(215, 176, 152, 102))
            };
            queueItemsPanel = new StackPanel { Spacing = 2, Margin = new Thickness(4, 2, 0, 0) };
            qStack.Children.Add(lblQueueHeader);
            qStack.Children.Add(queueItemsPanel);
            queueSection.Child = qStack;
            mainStack.Children.Add(queueSection);

            lblCinemaQueueHint = new TextBlock
            {
                FontSize = 11,
                Foreground = new SolidColorBrush(Color.FromArgb(190, 178, 170, 152)),
                HorizontalAlignment = HorizontalAlignment.Center,
                TextTrimming = TextTrimming.CharacterEllipsis,
                IsVisible = false
            };
            mainStack.Children.Add(lblCinemaQueueHint);

            // Toast notification banner
            toastBorder = new Border
            {
                CornerRadius = new CornerRadius(5),
                Padding = new Thickness(8, 4),
                IsVisible = false
            };
            lblToast = new TextBlock
            {
                FontSize = 11.5,
                TextTrimming = TextTrimming.CharacterEllipsis
            };
            toastBorder.Child = lblToast;
            mainStack.Children.Add(toastBorder);

            // Expandable Settings Drawer
            settingsDrawer = BuildSettingsDrawer();
            mainStack.Children.Add(settingsDrawer);

            cardBorder.Child = mainStack;
            Content = cardBorder;

            ApplyConfigVisuals();
        }

        private Border BuildSettingsDrawer()
        {
            var drawer = new Border
            {
                BorderBrush = new SolidColorBrush(Color.FromArgb(160, 212, 175, 92)),
                BorderThickness = new Thickness(0, 1, 0, 0),
                Padding = new Thickness(0, 8, 0, 2),
                IsVisible = false
            };

            var stack = new StackPanel { Spacing = 5 };
            stack.Children.Add(new TextBlock
            {
                Text = "OVERLAY SETTINGS (Auto-Saved)",
                FontSize = 11,
                FontWeight = FontWeight.Bold,
                Foreground = new SolidColorBrush(Color.FromArgb(240, 212, 175, 92)),
                Margin = new Thickness(0, 0, 0, 2)
            });

            // Layout Mode switcher (Compact Card vs Bottom Subtitles Cinema)
            var layoutRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
            layoutRow.Children.Add(new TextBlock
            {
                Text = "Overlay Layout",
                FontSize = 11.5,
                Foreground = new SolidColorBrush(Color.FromArgb(240, 224, 218, 204)),
                VerticalAlignment = VerticalAlignment.Center
            });
            btnLayoutMode = CreatePillButton("Compact Card", accent: true, onClick: CycleLayoutMode);
            btnLayoutMode.Width = 148;
            Grid.SetColumn(btnLayoutMode, 1);
            layoutRow.Children.Add(btnLayoutMode);
            stack.Children.Add(layoutRow);

            stack.Children.Add(CreateStepperRow("Overlay Width", out valWidth,
                () => AdjustCfg(() => { if (cfg.IsCinema) cfg.CinemaWidth -= 40; else cfg.Width -= 20; }),
                () => AdjustCfg(() => { if (cfg.IsCinema) cfg.CinemaWidth += 40; else cfg.Width += 20; })));
            rowTitleSize = CreateStepperRow("Quest Title Size", out valTitle, () => AdjustCfg(() => cfg.FontTitle -= 1), () => AdjustCfg(() => cfg.FontTitle += 1));
            rowNpcSize = CreateStepperRow("NPC Name Size", out valNpc, () => AdjustCfg(() => cfg.FontNpc -= 1), () => AdjustCfg(() => cfg.FontNpc += 1));
            stack.Children.Add(rowTitleSize);
            stack.Children.Add(rowNpcSize);
            stack.Children.Add(CreateStepperRow("Subtitle Size", out valSub,
                () => AdjustCfg(() => { if (cfg.IsCinema) cfg.CinemaFontSubtitle -= 1; else cfg.FontSubtitle -= 1; }),
                () => AdjustCfg(() => { if (cfg.IsCinema) cfg.CinemaFontSubtitle += 1; else cfg.FontSubtitle += 1; })));
            rowQueueSize = CreateStepperRow("Queue List Size", out valQueue, () => AdjustCfg(() => cfg.FontQueue -= 1), () => AdjustCfg(() => cfg.FontQueue += 1));
            stack.Children.Add(rowQueueSize);
            stack.Children.Add(CreateStepperRow("Subtitle Max Lines", out valLines,
                () => AdjustCfg(() => { if (cfg.IsCinema) cfg.CinemaMaxLines -= 1; else cfg.SubtitleMaxLines -= 1; }),
                () => AdjustCfg(() => { if (cfg.IsCinema) cfg.CinemaMaxLines += 1; else cfg.SubtitleMaxLines += 1; })));
            rowPortraitSize = CreateStepperRow("Portrait Size", out valPortrait, () => AdjustCfg(() => cfg.PortraitSize -= 4), () => AdjustCfg(() => cfg.PortraitSize += 4));
            stack.Children.Add(rowPortraitSize);
            rowBottomOffset = CreateStepperRow("Bottom Offset", out valBottomOffset,
                () => AdjustCfg(() => { cfg.CinemaBottomOffset -= 15; cfg.CinemaX = null; cfg.CinemaY = null; }),
                () => AdjustCfg(() => { cfg.CinemaBottomOffset += 15; cfg.CinemaX = null; cfg.CinemaY = null; }));
            stack.Children.Add(rowBottomOffset);
            stack.Children.Add(CreateStepperRow("Backdrop Opacity", out valOpacity,
                () => AdjustCfg(() => { if (cfg.IsCinema) cfg.CinemaOpacityPercent -= 5; else cfg.OpacityPercent -= 5; }),
                () => AdjustCfg(() => { if (cfg.IsCinema) cfg.CinemaOpacityPercent += 5; else cfg.OpacityPercent += 5; })));

            // Subtitle style selector row
            var styleRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
            styleRow.Children.Add(new TextBlock
            {
                Text = "Subtitle Style",
                FontSize = 11.5,
                Foreground = new SolidColorBrush(Color.FromArgb(240, 224, 218, 204)),
                VerticalAlignment = VerticalAlignment.Center
            });
            btnStyle = CreatePillButton("Karaoke", accent: true, onClick: CycleSubtitleStyle);
            btnStyle.Width = 148;
            Grid.SetColumn(btnStyle, 1);
            styleRow.Children.Add(btnStyle);
            stack.Children.Add(styleRow);

            // Toggle row: Subtitles / Portrait (or Speaker in Cinema) / Queue
            var toggleGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,5,*,5,*"), Margin = new Thickness(0, 2, 0, 0) };
            btnToggleSubs = CreatePillButton("Subs: ON", accent: false, onClick: ToggleSubtitles);
            btnTogglePortrait = CreatePillButton("Portrait: ON", accent: false, onClick: TogglePortraitOrSpeaker);
            btnToggleQueue = CreatePillButton("Queue: ON", accent: false, onClick: ToggleQueue);
            Grid.SetColumn(btnToggleSubs, 0);
            Grid.SetColumn(btnTogglePortrait, 2);
            Grid.SetColumn(btnToggleQueue, 4);
            toggleGrid.Children.Add(btnToggleSubs);
            toggleGrid.Children.Add(btnTogglePortrait);
            toggleGrid.Children.Add(btnToggleQueue);
            stack.Children.Add(toggleGrid);

            btnSnapBottomCenter = CreatePillButton("Snap to Bottom Center", accent: false, onClick: SnapCinemaBottomCenter);
            btnSnapBottomCenter.HorizontalAlignment = HorizontalAlignment.Stretch;
            stack.Children.Add(btnSnapBottomCenter);

            // Click-through lock button
            btnToggleLock = CreatePillButton("Click-Through: UNLOCKED (Drag to move)", accent: false, onClick: ToggleLock);
            btnToggleLock.HorizontalAlignment = HorizontalAlignment.Stretch;
            stack.Children.Add(btnToggleLock);

            stack.Children.Add(new TextBlock
            {
                Text = "Tip: Use Borderless Windowed mode in LOTRO for overlay visibility.",
                FontSize = 10,
                Foreground = new SolidColorBrush(Color.FromArgb(180, 168, 162, 148)),
                TextWrapping = TextWrapping.Wrap,
                Margin = new Thickness(0, 2, 0, 0)
            });

            drawer.Child = stack;
            return drawer;
        }

        private Grid CreateStepperRow(string label, out TextBlock valueBlock, Action onDec, Action onInc)
        {
            var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto,54,Auto") };
            row.Children.Add(new TextBlock
            {
                Text = label,
                FontSize = 11.5,
                Foreground = new SolidColorBrush(Color.FromArgb(240, 224, 218, 204)),
                VerticalAlignment = VerticalAlignment.Center
            });

            var btnDec = CreateSmallStepButton("-", onDec);
            Grid.SetColumn(btnDec, 1);
            row.Children.Add(btnDec);

            valueBlock = new TextBlock
            {
                FontSize = 11.5,
                FontWeight = FontWeight.Bold,
                Foreground = new SolidColorBrush(Color.FromArgb(250, 246, 224, 158)),
                HorizontalAlignment = HorizontalAlignment.Center,
                VerticalAlignment = VerticalAlignment.Center
            };
            Grid.SetColumn(valueBlock, 2);
            row.Children.Add(valueBlock);

            var btnInc = CreateSmallStepButton("+", onInc);
            Grid.SetColumn(btnInc, 3);
            row.Children.Add(btnInc);

            return row;
        }

        private static Button CreateSmallStepButton(string text, Action onClick)
        {
            var btn = new Button
            {
                Content = text,
                Width = 24,
                Height = 22,
                Padding = new Thickness(0),
                FontSize = 12,
                FontWeight = FontWeight.Bold,
                HorizontalContentAlignment = HorizontalAlignment.Center,
                VerticalContentAlignment = VerticalAlignment.Center,
                CornerRadius = new CornerRadius(4),
                Background = new SolidColorBrush(Color.FromArgb(232, 42, 40, 38)),
                BorderBrush = new SolidColorBrush(Color.FromArgb(190, 118, 110, 96)),
                BorderThickness = new Thickness(1),
                Foreground = new SolidColorBrush(Color.FromArgb(248, 228, 222, 208)),
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            btn.Click += (_, _) => onClick();
            return btn;
        }

        private static Button CreatePillButton(string text, bool accent, Action onClick)
        {
            var btn = new Button
            {
                Content = text,
                Height = 24,
                Padding = new Thickness(6, 0),
                FontSize = 11,
                FontWeight = FontWeight.SemiBold,
                HorizontalAlignment = HorizontalAlignment.Stretch,
                HorizontalContentAlignment = HorizontalAlignment.Center,
                VerticalContentAlignment = VerticalAlignment.Center,
                CornerRadius = new CornerRadius(5),
                BorderThickness = new Thickness(1),
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            ApplyPillStyle(btn, accent);
            btn.Click += (_, _) => onClick();
            return btn;
        }

        private static void ApplyPillStyle(Button btn, bool active)
        {
            if (active)
            {
                btn.Background = new SolidColorBrush(Color.FromArgb(236, 94, 76, 40));
                btn.BorderBrush = new SolidColorBrush(Color.FromArgb(230, 212, 175, 92));
                btn.Foreground = new SolidColorBrush(Color.FromArgb(255, 246, 224, 158));
            }
            else
            {
                btn.Background = new SolidColorBrush(Color.FromArgb(232, 42, 40, 38));
                btn.BorderBrush = new SolidColorBrush(Color.FromArgb(190, 118, 110, 96));
                btn.Foreground = new SolidColorBrush(Color.FromArgb(248, 228, 222, 208));
            }
        }

        private void AdjustCfg(Action mutate)
        {
            mutate();
            cfg.Clamp();
            onConfigChanged();
            RefreshUi();
            ApplyCurrentPosition();
        }

        public void CycleLayoutMode()
        {
            cfg.LayoutMode = cfg.IsCinema ? "card" : "cinema";
            onConfigChanged();
            ShowToast($"Overlay Layout: {OverlayConfig.LayoutDisplayLabel(cfg.LayoutMode)}", 2.2);
            ApplyCurrentPosition();
        }

        public void SetLayoutMode(string mode)
        {
            string norm = string.Equals(mode, "cinema", StringComparison.OrdinalIgnoreCase) ? "cinema" : "card";
            cfg.LayoutMode = norm;
            RefreshUi();
            ApplyCurrentPosition();
        }

        private void TogglePortraitOrSpeaker()
        {
            if (cfg.IsCinema)
            {
                cfg.CinemaShowSpeaker = !cfg.CinemaShowSpeaker;
                onConfigChanged();
                ShowToast($"Speaker Header: {(cfg.CinemaShowSpeaker ? "ON" : "OFF")}", 2.0);
            }
            else
            {
                TogglePortrait();
            }
        }

        private void SnapCinemaBottomCenter()
        {
            cfg.CinemaX = null;
            cfg.CinemaY = null;
            onConfigChanged();
            ApplyCurrentPosition();
            ShowToast("Centered at bottom of screen", 2.0);
        }

        // ------------------------------------------------------------------
        // Win32 focus-safe topmost & click-through + Screen bounds clamping
        // ------------------------------------------------------------------
        private void ApplyWin32OverlayStyles()
        {
            if (!OperatingSystem.IsWindows()) return;
            try
            {
                IntPtr hwnd = TryGetPlatformHandle()?.Handle ?? IntPtr.Zero;
                if (hwnd == IntPtr.Zero) return;

                long ex = GetWindowLongPtr64(hwnd, GWL_EXSTYLE);
                long next = ex | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE;
                bool wantTransparent = cfg.Locked && !settingsOpen;
                if (wantTransparent) next |= WS_EX_TRANSPARENT;
                else next &= ~WS_EX_TRANSPARENT;

                if (next != ex)
                    SetWindowLongPtr64(hwnd, GWL_EXSTYLE, (nint)next);

                SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED);
            }
            catch { }
        }

        private void ApplyCurrentPosition()
        {
            try
            {
                if (Screens?.All == null || Screens.All.Count == 0)
                {
                    Position = new PixelPoint(cfg.X, cfg.Y);
                    return;
                }

                if (cfg.IsCinema && (!cfg.CinemaX.HasValue || !cfg.CinemaY.HasValue))
                {
                    var scr = Screens.Primary ?? Screens.All[0];
                    var wa = scr.WorkingArea;
                    double scale = scr.Scaling > 0 ? scr.Scaling : 1.0;
                    int winW = (int)Math.Round(cfg.CinemaWidth * scale);
                    double logicalH = Bounds.Height > 10 ? Bounds.Height : (ClientSize.Height > 10 ? ClientSize.Height : 90);
                    int winH = (int)Math.Round(logicalH * scale);
                    int x = wa.X + Math.Max(0, (wa.Width - winW) / 2);
                    int y = Math.Max(wa.Y + 12, wa.Bottom - winH - (int)Math.Round(cfg.CinemaBottomOffset * scale));
                    Position = new PixelPoint(x, y);
                    return;
                }

                int curX = cfg.IsCinema ? (cfg.CinemaX ?? cfg.X) : cfg.X;
                int curY = cfg.IsCinema ? (cfg.CinemaY ?? cfg.Y) : cfg.Y;
                bool visibleOnAnyScreen = false;
                foreach (var scr in Screens.All)
                {
                    var wa = scr.WorkingArea;
                    if (curX + 80 >= wa.X && curX <= wa.Right - 60 && curY + 40 >= wa.Y && curY <= wa.Bottom - 40)
                    {
                        visibleOnAnyScreen = true;
                        break;
                    }
                }
                if (!visibleOnAnyScreen)
                {
                    if (cfg.IsCinema)
                    {
                        cfg.CinemaX = null;
                        cfg.CinemaY = null;
                        onConfigChanged();
                        ApplyCurrentPosition();
                        return;
                    }
                    var primary = Screens.Primary ?? Screens.All[0];
                    curX = primary.WorkingArea.X + 24;
                    curY = primary.WorkingArea.Y + 24;
                    cfg.X = curX;
                    cfg.Y = curY;
                    onConfigChanged();
                }
                Position = new PixelPoint(curX, curY);
            }
            catch { }
        }

        private void OnCardPointerPressed(object? sender, PointerPressedEventArgs e)
        {
            if (cfg.Locked && !settingsOpen) return;
            if (!e.GetCurrentPoint(this).Properties.IsLeftButtonPressed) return;
            // Don't start dragging when clicking interactive controls (buttons)
            if (e.Source is Control src)
            {
                Control? cur = src;
                while (cur != null)
                {
                    if (cur is Button) return;
                    cur = cur.Parent as Control;
                }
            }
            isDragging = true;
            dragStartScreen = this.PointToScreen(e.GetPosition(this));
            dragStartWinPos = Position;
            e.Pointer.Capture(cardBorder);
            e.Handled = true;
        }

        private void OnCardPointerMoved(object? sender, PointerEventArgs e)
        {
            if (!isDragging) return;
            var curScreen = this.PointToScreen(e.GetPosition(this));
            int nx = dragStartWinPos.X + (curScreen.X - dragStartScreen.X);
            int ny = dragStartWinPos.Y + (curScreen.Y - dragStartScreen.Y);
            Position = new PixelPoint(nx, ny);
            if (cfg.IsCinema)
            {
                cfg.CinemaX = nx;
                cfg.CinemaY = ny;
            }
            else
            {
                cfg.X = nx;
                cfg.Y = ny;
            }
            e.Handled = true;
        }

        private void OnCardPointerReleased(object? sender, PointerReleasedEventArgs e)
        {
            if (!isDragging) return;
            isDragging = false;
            e.Pointer.Capture(null);
            ApplyCurrentPosition();
            onConfigChanged();
            e.Handled = true;
        }

        // ------------------------------------------------------------------
        // Portrait Resolution
        // ------------------------------------------------------------------
        private static string Slugify(string name) =>
            Regex.Replace((name ?? "").Trim().ToLowerInvariant(), @"[^a-z0-9]+", "_").Trim('_');

        private string? FindPortraitPath(int? npcId, string npcName, string category)
        {
            string[] exts = { ".png", ".jpg", ".jpeg", ".webp" };
            if (npcId.HasValue && Directory.Exists(portraitsDir))
            {
                foreach (var ext in exts)
                {
                    string p = Path.Combine(portraitsDir, $"{npcId.Value}{ext}");
                    if (File.Exists(p)) return p;
                }
            }
            string slug = Slugify(npcName);
            if (!string.IsNullOrEmpty(slug) && Directory.Exists(portraitsDir))
            {
                foreach (var ext in exts)
                {
                    string p = Path.Combine(portraitsDir, $"{slug}{ext}");
                    if (File.Exists(p)) return p;
                }
            }
            string catSlug = Slugify(category);
            if (!string.IsNullOrEmpty(catSlug) && Directory.Exists(placeholdersDir))
            {
                foreach (var ext in exts)
                {
                    string p = Path.Combine(placeholdersDir, $"{catSlug}{ext}");
                    if (File.Exists(p)) return p;
                }
                string race = catSlug.Split('_')[0];
                foreach (var ext in exts)
                {
                    string p = Path.Combine(placeholdersDir, $"{race}{ext}");
                    if (File.Exists(p)) return p;
                }
            }
            return null;
        }

        private Bitmap? LoadCachedBitmap(string path)
        {
            if (bitmapCache.TryGetValue(path, out var existing))
                return existing;
            try
            {
                if (bitmapCache.Count > 48)
                {
                    foreach (var b in bitmapCache.Values) b?.Dispose();
                    bitmapCache.Clear();
                }
                using var fs = File.OpenRead(path);
                var bmp = new Bitmap(fs);
                bitmapCache[path] = bmp;
                return bmp;
            }
            catch
            {
                bitmapCache[path] = null;
                return null;
            }
        }

        private void UpdatePortraitVisual(int? npcId, string npcName, string category)
        {
            int sz = cfg.PortraitSize;
            portraitHost.Width = sz;
            portraitHost.Height = sz;
            portraitHost.CornerRadius = new CornerRadius(Math.Clamp(sz / 8, 4, 8));

            string? path = FindPortraitPath(npcId, npcName, category);
            Bitmap? bmp = path != null ? LoadCachedBitmap(path) : null;
            if (bmp != null)
            {
                portraitImage.Source = bmp;
                portraitImage.IsVisible = true;
                portraitMonogram.IsVisible = false;
                portraitHost.Background = Brushes.Transparent;
                return;
            }

            portraitImage.IsVisible = false;
            portraitMonogram.IsVisible = true;
            string catL = (category ?? "").ToLowerInvariant();
            string race = !string.IsNullOrEmpty(catL)
                ? catL.Split('_')[0]
                : (string.Equals(npcName, "Narrator", StringComparison.OrdinalIgnoreCase) ? "narrator" : "man");
            var (bg, fg, code) = RaceMonograms.TryGetValue(race, out var m) ? m : RaceMonograms["man"];
            portraitHost.Background = new SolidColorBrush(bg);
            portraitMonogram.Foreground = new SolidColorBrush(fg);
            portraitMonogram.FontSize = Math.Max(11, Math.Round(sz * 0.34));
            portraitMonogram.Text = code;
        }

        private void EnsureTopmostOrder()
        {
            if (!isDisposed && IsVisible)
            {
                ApplyWin32OverlayStyles();
            }
        }

        // ------------------------------------------------------------------
        // Public API (called from MainWindow on UI thread)
        // ------------------------------------------------------------------
        public void SetNowPlaying(string title, string npcName, int? npcId, string category)
        {
            nowPlayingTitle = (title ?? "Dialogue").Trim();
            nowPlayingNpc = (npcName ?? "").Trim();
            nowPlayingNpcId = npcId;
            nowPlayingCategory = (category ?? "").Trim();
            subtitleCanvas.Clear();
            RefreshUi();
            EnsureTopmostOrder();
        }

        public void ClearNowPlaying()
        {
            nowPlayingTitle = "";
            nowPlayingNpc = "";
            nowPlayingNpcId = null;
            nowPlayingCategory = "";
            subtitleCanvas.Clear();
            RefreshUi();
        }

        public void SetQueueItems(List<OverlayQueueItem> items)
        {
            queueItems.Clear();
            if (items != null) queueItems.AddRange(items);
            RefreshUi();
        }

        public void ScheduleSubtitles(List<SubtitleEntry> entries)
        {
            subtitleCanvas.SetSchedule(entries);
            RefreshUi();
            EnsureTopmostOrder();
        }

        public void SetStreamSentence(
            string text, double duration, double leadPad, string nextText, int index,
            List<string>? allSentences, bool isNarr, List<bool>? allNarr)
        {
            subtitleCanvas.SetStreamSentence(text, duration, leadPad, nextText, index, allSentences, isNarr, allNarr);
            RefreshUi();
            if (index == 0)
            {
                EnsureTopmostOrder();
            }
        }

        public void SetSubtitleText(string text)
        {
            subtitleCanvas.SetPlainText(text);
            RefreshUi();
            EnsureTopmostOrder();
        }

        public void ClearSubtitles()
        {
            subtitleCanvas.Clear();
            RefreshUi();
        }

        public void ShowToast(string message, double durationSec = 3.0, bool isError = false)
        {
            toastText = (message ?? "").Trim();
            toastIsError = isError;
            toastUntilUtc = DateTime.UtcNow.AddSeconds(Math.Max(0.5, durationSec));
            RefreshUi();
            EnsureTopmostOrder();
        }

        public void ToggleSettings()
        {
            settingsOpen = !settingsOpen;
            ApplyWin32OverlayStyles();
            RefreshUi();
        }

        public void OpenSettingsPreview()
        {
            settingsOpen = true;
            ApplyWin32OverlayStyles();
            RefreshUi();
        }

        public void ToggleLock()
        {
            cfg.Locked = !cfg.Locked;
            onConfigChanged();
            ApplyWin32OverlayStyles();
            ShowToast(cfg.Locked ? "Overlay Locked (Click-Through)" : "Overlay Unlocked", 2.2);
        }

        public void ToggleSubtitles()
        {
            cfg.ShowSubtitles = !cfg.ShowSubtitles;
            onConfigChanged();
            ShowToast($"Subtitles: {(cfg.ShowSubtitles ? "ON" : "OFF")}", 2.0);
        }

        public void TogglePortrait()
        {
            cfg.ShowPortrait = !cfg.ShowPortrait;
            onConfigChanged();
            ShowToast($"Portrait: {(cfg.ShowPortrait ? "ON" : "OFF")}", 2.0);
        }

        public void ToggleQueue()
        {
            cfg.ShowQueue = !cfg.ShowQueue;
            onConfigChanged();
            ShowToast($"Queue List: {(cfg.ShowQueue ? "ON" : "OFF")}", 2.0);
        }

        public void CycleSubtitleStyle()
        {
            int idx = Array.IndexOf(OverlayConfig.SubtitleStyles, cfg.SubtitleStyle);
            cfg.SubtitleStyle = OverlayConfig.SubtitleStyles[(idx + 1) % OverlayConfig.SubtitleStyles.Length];
            onConfigChanged();
            ShowToast($"Subtitle Style: {OverlayConfig.StyleDisplayLabel(cfg.SubtitleStyle)}", 2.2);
        }

        private static string JsonString(JsonElement el, string prop, string fallback = "") =>
            el.TryGetProperty(prop, out var p) && p.ValueKind == JsonValueKind.String ? (p.GetString() ?? fallback) : fallback;

        private static int JsonInt(JsonElement el, string prop, int fallback = 0) =>
            el.TryGetProperty(prop, out var p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int v) ? v : fallback;

        private static int? JsonNullableInt(JsonElement el, string prop) =>
            el.TryGetProperty(prop, out var p) && p.ValueKind == JsonValueKind.Number && p.TryGetInt32(out int v) ? v : null;

        private static double JsonDouble(JsonElement el, string prop, double fallback = 0.0) =>
            el.TryGetProperty(prop, out var p) && p.ValueKind == JsonValueKind.Number && p.TryGetDouble(out double v) ? v : fallback;

        private static bool JsonBool(JsonElement el, string prop, bool fallback = false) =>
            el.TryGetProperty(prop, out var p) && (p.ValueKind == JsonValueKind.True || p.ValueKind == JsonValueKind.False)
                ? p.GetBoolean()
                : fallback;

        public void HandleJsonEvent(JsonElement root)
        {
            try
            {
                string type = JsonString(root, "type");
                if (string.IsNullOrEmpty(type)) return;

                switch (type)
                {
                    case "now_playing":
                        SetNowPlaying(
                            JsonString(root, "title", "Dialogue"),
                            JsonString(root, "npc"),
                            JsonNullableInt(root, "npc_id"),
                            JsonString(root, "category"));
                        break;

                    case "clear_now_playing":
                        ClearNowPlaying();
                        break;

                    case "queue":
                        var qList = new List<OverlayQueueItem>();
                        if (root.TryGetProperty("items", out var itemsProp) && itemsProp.ValueKind == JsonValueKind.Array)
                        {
                            foreach (var el in itemsProp.EnumerateArray())
                            {
                                string qt = JsonString(el, "title");
                                string qn = JsonString(el, "npc");
                                if (!string.IsNullOrEmpty(qt))
                                    qList.Add(new OverlayQueueItem { Title = qt, Npc = qn });
                            }
                        }
                        SetQueueItems(qList);
                        break;

                    case "sub_schedule":
                        var entries = new List<SubtitleEntry>();
                        if (root.TryGetProperty("entries", out var ep) && ep.ValueKind == JsonValueKind.Array)
                        {
                            foreach (var el in ep.EnumerateArray())
                            {
                                string txt = JsonString(el, "text");
                                if (string.IsNullOrWhiteSpace(txt)) continue;
                                double t = JsonDouble(el, "t", 0.0);
                                double d = JsonDouble(el, "d", Math.Max(0.8, txt.Length / 14.0));
                                bool nr = JsonBool(el, "narr", false);
                                entries.Add(new SubtitleEntry { StartSec = t, DurationSec = Math.Max(0.2, d), Text = txt, IsNarration = nr });
                            }
                        }
                        ScheduleSubtitles(entries);
                        break;

                    case "sub_stream":
                        string sText = JsonString(root, "text");
                        double sDur = JsonDouble(root, "d", 0.0);
                        double sLead = JsonDouble(root, "lead_pad", 0.0);
                        string sNext = JsonString(root, "next_text");
                        int sIdx = JsonInt(root, "index", 0);
                        bool sNarr = JsonBool(root, "narr", false);
                        List<string>? allS = null;
                        if (root.TryGetProperty("all_sentences", out var asP) && asP.ValueKind == JsonValueKind.Array)
                        {
                            allS = new List<string>();
                            foreach (var el in asP.EnumerateArray())
                                allS.Add(el.ValueKind == JsonValueKind.String ? (el.GetString() ?? "") : "");
                        }
                        List<bool>? allN = null;
                        if (root.TryGetProperty("all_narr", out var anP) && anP.ValueKind == JsonValueKind.Array)
                        {
                            allN = new List<bool>();
                            foreach (var el in anP.EnumerateArray())
                                allN.Add(el.ValueKind == JsonValueKind.True);
                        }
                        SetStreamSentence(sText, sDur, sLead, sNext, sIdx, allS, sNarr, allN);
                        break;

                    case "sub_text":
                        SetSubtitleText(JsonString(root, "text"));
                        break;

                    case "sub_clear":
                        ClearSubtitles();
                        break;

                    case "toast":
                        ShowToast(
                            JsonString(root, "message"),
                            JsonDouble(root, "duration", 3.0),
                            JsonBool(root, "is_error", false));
                        break;

                    case "action":
                        switch (JsonString(root, "action"))
                        {
                            case "toggle_settings": ToggleSettings(); break;
                            case "cycle_style": CycleSubtitleStyle(); break;
                            case "toggle_lock": ToggleLock(); break;
                            case "toggle_subtitles": ToggleSubtitles(); break;
                            case "toggle_portrait": TogglePortrait(); break;
                        }
                        break;
                }
            }
            catch
            {
                // Never allow malformed overlay IPC payloads to terminate the GUI host.
            }
        }

        // ------------------------------------------------------------------
        // Layout & Animation Loop
        // ------------------------------------------------------------------
        private void ApplyConfigVisuals()
        {
            cfg.Clamp();
            bool cinema = cfg.IsCinema;
            int activeW = cinema ? cfg.CinemaWidth : cfg.Width;
            int activeOp = cinema ? cfg.CinemaOpacityPercent : cfg.OpacityPercent;
            int activeSubPt = cinema ? cfg.CinemaFontSubtitle : cfg.FontSubtitle;
            int activeMaxL = cinema ? cfg.CinemaMaxLines : cfg.SubtitleMaxLines;

            Width = activeW;
            byte bgAlpha = (byte)Math.Clamp((int)Math.Round(activeOp * 2.55), 140, 255);
            if (cinema)
            {
                // Darker cinematic backdrop for effortless readability over bright or busy terrain
                cardBorder.Background = new SolidColorBrush(Color.FromArgb(bgAlpha, 8, 8, 10));
                cardBorder.BorderBrush = new SolidColorBrush(Color.FromArgb(115, 148, 124, 72));
                cardBorder.CornerRadius = new CornerRadius(8);
                cardBorder.Padding = new Thickness(18, 9, 18, 10);
            }
            else
            {
                cardBorder.Background = new SolidColorBrush(Color.FromArgb(bgAlpha, 16, 15, 14));
                cardBorder.BorderBrush = new SolidColorBrush(Color.FromArgb(205, 176, 142, 72));
                cardBorder.CornerRadius = new CornerRadius(10);
                cardBorder.Padding = new Thickness(12, 10, 12, 10);
            }

            lblQuestTitle.FontSize = cfg.FontTitle;
            lblNpcName.FontSize = cfg.FontNpc;

            btnLayoutMode.Content = OverlayConfig.LayoutDisplayLabel(cfg.LayoutMode);
            rowTitleSize.IsVisible = !cinema;
            rowNpcSize.IsVisible = !cinema;
            rowQueueSize.IsVisible = !cinema;
            rowPortraitSize.IsVisible = !cinema;
            rowBottomOffset.IsVisible = cinema;
            btnSnapBottomCenter.IsVisible = cinema;

            valWidth.Text = $"{activeW}px";
            valTitle.Text = $"{cfg.FontTitle}pt";
            valNpc.Text = $"{cfg.FontNpc}pt";
            valSub.Text = $"{activeSubPt}pt";
            valQueue.Text = $"{cfg.FontQueue}pt";
            valLines.Text = $"{activeMaxL}";
            valPortrait.Text = $"{cfg.PortraitSize}px";
            valBottomOffset.Text = $"{cfg.CinemaBottomOffset}px";
            valOpacity.Text = $"{activeOp}%";

            btnStyle.Content = OverlayConfig.StyleDisplayLabel(cfg.SubtitleStyle);
            btnToggleSubs.Content = $"Subs: {(cfg.ShowSubtitles ? "ON" : "OFF")}";
            btnTogglePortrait.Content = cinema
                ? $"Speaker: {(cfg.CinemaShowSpeaker ? "ON" : "OFF")}"
                : $"Portrait: {(cfg.ShowPortrait ? "ON" : "OFF")}";
            btnToggleQueue.Content = $"Queue: {(cfg.ShowQueue ? "ON" : "OFF")}";
            ApplyPillStyle(btnToggleSubs, cfg.ShowSubtitles);
            ApplyPillStyle(btnTogglePortrait, cinema ? cfg.CinemaShowSpeaker : cfg.ShowPortrait);
            ApplyPillStyle(btnToggleQueue, cfg.ShowQueue);

            string lockHk = string.IsNullOrWhiteSpace(cfg.LockHotkey) ? "" : $" ({cfg.LockHotkey.ToUpperInvariant()})";
            btnToggleLock.Content = cfg.Locked
                ? $"Click-Through: LOCKED{lockHk}"
                : "Click-Through: UNLOCKED (Drag to move)";
            ApplyPillStyle(btnToggleLock, cfg.Locked);

            btnCog.Content = settingsOpen ? "✕" : "⚙";
            btnCog.Opacity = (cinema && !settingsOpen) ? 0.45 : 1.0;
            ApplyPillStyle(btnCog, settingsOpen);
        }

        public void RefreshUi()
        {
            if (isDisposed) return;

            bool cinema = cfg.IsCinema;
            bool layoutChanged = !string.Equals(lastAppliedLayoutMode, cfg.LayoutMode, StringComparison.OrdinalIgnoreCase);
            lastAppliedLayoutMode = cfg.LayoutMode;

            bool hasToast = !string.IsNullOrEmpty(toastText) && DateTime.UtcNow < toastUntilUtc;
            bool previewMode = settingsOpen && string.IsNullOrEmpty(nowPlayingTitle) && queueItems.Count == 0;

            string dispTitle = !string.IsNullOrEmpty(nowPlayingTitle) ? nowPlayingTitle : (previewMode ? "Too Close to Lórien" : "");
            string dispNpc = !string.IsNullOrEmpty(nowPlayingNpc) ? nowPlayingNpc : (previewMode ? "Hadroneth" : "");
            int? dispNpcId = !string.IsNullOrEmpty(nowPlayingTitle) ? nowPlayingNpcId : null;
            string dispCat = !string.IsNullOrEmpty(nowPlayingCategory) ? nowPlayingCategory : (previewMode ? "elf_female" : "");

            var dispQueue = queueItems.Count > 0
                ? queueItems
                : (previewMode
                    ? new List<OverlayQueueItem>
                    {
                        new() { Title = "The Shadow in the East", Npc = "Gimli" },
                        new() { Title = "Tools of the Smith", Npc = "Bósi" }
                    }
                    : new List<OverlayQueueItem>());

            ApplyConfigVisuals();

            int activeW = cinema ? cfg.CinemaWidth : cfg.Width;
            int activePad = cinema ? 38 : 26;
            int activeSubPt = cinema ? cfg.CinemaFontSubtitle : cfg.FontSubtitle;
            int activeMaxL = cinema ? cfg.CinemaMaxLines : cfg.SubtitleMaxLines;

            subtitleCanvas.Width = Math.Max(140, activeW - activePad);
            subtitleCanvas.ApplyAppearance(cfg.SubtitleStyle, activeSubPt, activeMaxL, previewMode, centered: cinema);

            bool showSubs = cfg.ShowSubtitles && subtitleCanvas.HasContent;
            bool showTitleRow = !string.IsNullOrEmpty(dispTitle);
            bool showQueue = cfg.ShowQueue && dispQueue.Count > 0;
            bool shouldBeVisible = cfg.Enabled && (showTitleRow || showSubs || showQueue || hasToast || settingsOpen)
                || settingsOpen; // Settings preview always shows even if Enabled checkbox was off

            if (!shouldBeVisible)
            {
                animTimer.Stop();
                if (IsVisible) Hide();
                return;
            }

            if (cinema)
            {
                // Classic bottom-screen movie/RPG subtitle bar
                portraitHost.IsVisible = false;
                cardTitleStack.IsVisible = false;
                string speakerLine = !string.IsNullOrEmpty(dispNpc) && !string.IsNullOrEmpty(dispTitle)
                    ? $"{dispNpc}  •  {dispTitle}"
                    : (!string.IsNullOrEmpty(dispNpc) ? dispNpc : dispTitle);
                bool showSpeaker = cfg.CinemaShowSpeaker && !string.IsNullOrEmpty(speakerLine);
                lblCinemaSpeaker.IsVisible = showSpeaker;
                lblCinemaSpeaker.Text = speakerLine;
                headerGrid.IsVisible = showSpeaker || settingsOpen || !showSubs;

                subDivider.IsVisible = false;
                subtitleCanvas.IsVisible = showSubs;

                queueSection.IsVisible = false;
                lblCinemaQueueHint.IsVisible = showQueue;
                if (showQueue)
                {
                    var first = dispQueue[0];
                    string more = dispQueue.Count > 1 ? $"  (+{dispQueue.Count - 1} more)" : "";
                    lblCinemaQueueHint.Text = $"Next: {first.Title}{more}";
                }
            }
            else
            {
                // Compact Card mode
                headerGrid.IsVisible = true;
                lblCinemaSpeaker.IsVisible = false;
                cardTitleStack.IsVisible = showTitleRow;
                portraitHost.IsVisible = showTitleRow && cfg.ShowPortrait;
                if (portraitHost.IsVisible)
                    UpdatePortraitVisual(dispNpcId, dispNpc, dispCat);

                lblQuestTitle.IsVisible = showTitleRow;
                lblQuestTitle.Text = dispTitle;
                lblNpcName.IsVisible = showTitleRow && !string.IsNullOrEmpty(dispNpc);
                lblNpcName.Text = dispNpc;

                subDivider.IsVisible = showSubs && showTitleRow;
                subtitleCanvas.IsVisible = showSubs;

                lblCinemaQueueHint.IsVisible = false;
                queueSection.IsVisible = showQueue;
                if (showQueue)
                {
                    lblQueueHeader.Text = $"NEXT IN QUEUE ({dispQueue.Count})";
                    queueItemsPanel.Children.Clear();
                    int shown = Math.Min(dispQueue.Count, cfg.QueueMaxItems);
                    for (int i = 0; i < shown; i++)
                    {
                        var it = dispQueue[i];
                        string text = string.IsNullOrEmpty(it.Npc)
                            ? $"{i + 1}. {it.Title}"
                            : $"{i + 1}. {it.Title}  ({it.Npc})";
                        queueItemsPanel.Children.Add(new TextBlock
                        {
                            Text = text,
                            FontSize = cfg.FontQueue,
                            Foreground = new SolidColorBrush(Color.FromArgb(228, 216, 212, 200)),
                            TextTrimming = TextTrimming.CharacterEllipsis
                        });
                    }
                    int more = dispQueue.Count - shown;
                    if (more > 0)
                    {
                        queueItemsPanel.Children.Add(new TextBlock
                        {
                            Text = $"+ {more} more queued...",
                            FontSize = cfg.FontQueue,
                            Foreground = new SolidColorBrush(Color.FromArgb(195, 165, 158, 142))
                        });
                    }
                }
            }

            // Toast
            toastBorder.IsVisible = hasToast;
            if (hasToast)
            {
                toastBorder.Background = new SolidColorBrush(toastIsError
                    ? Color.FromArgb(232, 112, 34, 34)
                    : Color.FromArgb(232, 44, 72, 48));
                lblToast.Foreground = new SolidColorBrush(toastIsError
                    ? Color.FromRgb(255, 214, 214)
                    : Color.FromRgb(216, 246, 216));
                lblToast.Text = toastText;
            }

            // Settings Drawer
            settingsDrawer.IsVisible = settingsOpen;

            if (!IsVisible)
            {
                Show();
                ApplyWin32OverlayStyles();
                hasPositioned = true;
                Dispatcher.UIThread.Post(ApplyCurrentPosition, DispatcherPriority.Render);
            }
            else if (layoutChanged || (cinema && !cfg.CinemaX.HasValue && !cfg.CinemaY.HasValue))
            {
                Dispatcher.UIThread.Post(ApplyCurrentPosition, DispatcherPriority.Render);
            }

            // Keep timer running only when animating, previewing, or waiting for toast expiry
            bool needTimer = (showSubs && subtitleCanvas.IsAnimatingOrScrolling) || previewMode || hasToast;
            if (needTimer && !animTimer.IsEnabled) animTimer.Start();
            else if (!needTimer && animTimer.IsEnabled) animTimer.Stop();
        }

        private void OnAnimationTick(object? sender, EventArgs e)
        {
            if (isDisposed || !IsVisible)
            {
                animTimer.Stop();
                return;
            }

            bool hasToast = !string.IsNullOrEmpty(toastText) && DateTime.UtcNow < toastUntilUtc;
            if (toastBorder.IsVisible && !hasToast)
            {
                toastText = "";
                RefreshUi();
                return;
            }

            bool anim = subtitleCanvas.IsVisible && subtitleCanvas.Tick();
            bool previewMode = settingsOpen && string.IsNullOrEmpty(nowPlayingTitle) && queueItems.Count == 0;
            if (!anim && !previewMode && !hasToast)
            {
                animTimer.Stop();
            }
        }
    }
}
