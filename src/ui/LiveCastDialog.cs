using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using System.Windows.Forms;

sealed class LiveCastDialog : Form
{
    public sealed class Entry
    {
        public string id { get; set; }
        public string name { get; set; }
        public string body { get; set; }
        public string face { get; set; }
        public string hair { get; set; }
        public string owner { get; set; }
        public bool story { get; set; }
        public override string ToString() { return name ?? id ?? ""; }
    }

    public sealed class Catalog
    {
        public int format { get; set; }
        public Entry[] actors { get; set; }
        public Entry[] costumes { get; set; }
        public Entry[] hairstyles { get; set; }
    }

    enum Picker { Slot, Target, Actor, Costume, Hair }

    const int SlotCount = 5;
    const string SlotHeader = @"\Aslot:([1-5]):([a-z0-9]{4})?\z";
    sealed class Lineup
    {
        public string Target, Body, Face, Hair;
    }

    readonly SortedDictionary<int, Lineup> lineup = new SortedDictionary<int, Lineup>();
    int selectedSlot = 1;
    Entry[] hairChoices = new Entry[0];
    int selectedHairIndex = -1;

    readonly string selection;
    readonly float density;
    readonly bool canLaunch, animate = SystemInformation.IsMenuAnimationEnabled;
    readonly Stopwatch clock = new Stopwatch();
    readonly Timer frames = new Timer { Interval = 16 };
    readonly ScrollableList actors = new ScrollableList();
    readonly ActorTrigger slotTrigger, actorTrigger, targetTrigger, costumeTrigger, hairTrigger;
    readonly ToolStripDropDown actorMenu;
    readonly ToolStripControlHost actorMenuHost;
    readonly Label status;
    readonly RoundBtn apply, launch, reset, back;
    readonly RoundBtn[] animatedButtons;
    readonly List<Font> fonts = new List<Font>();
    readonly TableLayoutPanel grid;
    readonly Preview stage;
    Catalog catalog;
    bool renderingSnapshot;
    double lastFrame, selectedAt = -1;
    int selectedActorIndex = -1;
    Entry[] replaceableActors = new Entry[0];
    Entry[] costumeChoices = new Entry[0];
    int selectedCostumeIndex = -1;
    string selectedTarget = "";
    Picker activePicker;
    string appliedSelection = "";
    public event Action LaunchRequested;

    static bool Part(string value, string suffix)
    {
        return value != null && value.Length <= 126 && Regex.IsMatch(value, @"\Amdl_chr_[a-z0-9-]+_" + suffix + @"\z");
    }

    public LiveCastDialog(string root, bool canLaunch, float density)
    {
        this.canLaunch = canLaunch;
        this.density = Math.Max(.65f, Math.Min(3, density));
        selection = Path.Combine(root, "mitm", "live-cast-selection.txt");
        Text = "MV 换人";
        StartPosition = FormStartPosition.CenterParent;
        ShowInTaskbar = false;
        MinimizeBox = false;
        BackColor = UI.Bg;
        ForeColor = UI.Text;
        Font = UI.PixelFont(10, false, this.density);
        fonts.Add(Font);
        AutoScaleMode = AutoScaleMode.None;
        ClientSize = new Size(864, 556);
        MinimumSize = new Size(740, 530);
        MaximizeBox = false;

        grid = new TableLayoutPanel { Dock = DockStyle.Fill, Padding = PagePadding(11), ColumnCount = 2, RowCount = 3 };
        grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 53));
        grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 47));
        grid.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(60)));
        grid.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        grid.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(82)));
        Controls.Add(grid);
        var title = Caption("MV 换人", 22, true);
        title.Dock = DockStyle.Fill;
        title.Margin = Padding.Empty;
        title.Padding = new Padding(Px(13),0,0,0);
        title.Paint += delegate(object sender,PaintEventArgs e) {
            using(var brush = new SolidBrush(UI.Accent))
                e.Graphics.FillRectangle(brush,0,(title.Height-Px(29))/2,Px(4),Px(29));
        };
        grid.Controls.Add(title, 0, 0);
        var wardrobe = Button("闪耀色彩衣橱", false, delegate {
            using (var page = new ScspWardrobeDialog(root, this.density, true, selectedTarget))
                page.ShowDialog(TopLevelControl ?? this);
        });
        wardrobe.Width = Px(162);
        wardrobe.Margin = Padding.Empty;
        wardrobe.Anchor = AnchorStyles.Right;
        grid.Controls.Add(wardrobe, 1, 0);

        var choices = new TableLayoutPanel {
            Dock = DockStyle.Fill, AutoScroll = true, ColumnCount = 1, RowCount = 11, Margin = new Padding(0, 0, Px(24), 0)
        };
        foreach (int height in new[] { 26, 41, 33, 41, 33, 41, 33, 41, 33, 41 })
            choices.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(height)));
        choices.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        grid.Controls.Add(choices, 0, 1);

        slotTrigger = AddPicker(choices, 0, "表演者顺位", Picker.Slot);
        targetTrigger = AddPicker(choices, 2, "原出演者", Picker.Target);
        actorTrigger = AddPicker(choices, 4, "上台角色", Picker.Actor);
        costumeTrigger = AddPicker(choices, 6, "演出服装", Picker.Costume);
        hairTrigger = AddPicker(choices, 8, "发型", Picker.Hair);

        actors.DrawMode = DrawMode.OwnerDrawFixed;
        actors.ItemHeight = Px(33);
        actors.IntegralHeight = false;
        actors.BorderStyle = BorderStyle.None;
        actors.Font = Font;
        actors.DrawItem += DrawPickerItem;
        actors.MouseClick += delegate(object sender, MouseEventArgs e) {
            if (e.Button == MouseButtons.Left) CommitChoice(actors.IndexFromPoint(e.Location));
        };
        actors.KeyDown += delegate(object sender, KeyEventArgs e) {
            if (e.KeyCode == Keys.Enter || e.KeyCode == Keys.Space) { CommitChoice(actors.SelectedIndex); e.SuppressKeyPress = true; }
            else if (e.KeyCode == Keys.Escape) { actorMenu.Close(); ActiveTrigger.Focus(); e.SuppressKeyPress = true; }
        };
        var popup = new PickerSurface(this);
        popup.Controls.Add(actors);
        popup.Controls.Add(new ScrollRail(this, actors) { Dock = DockStyle.Right, Width = Px(13) });
        actors.Dock = DockStyle.Fill;
        popup.Padding = new Padding(Px(9));
        actorMenuHost = new ToolStripControlHost(popup) { AutoSize = false, Margin = Padding.Empty, Padding = Padding.Empty };
        actorMenu = new ToolStripDropDown { AutoSize = false, Padding = Padding.Empty };
        actorMenu.Items.Add(actorMenuHost);
        stage = new Preview(this) { Dock = DockStyle.Fill, Margin = Padding.Empty, AccessibleName = "登台安排" };
        grid.Controls.Add(stage, 1, 1);
        var footer = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, RowCount = 2 };
        footer.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 22));
        footer.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 78));
        footer.RowStyles.Add(new RowStyle(SizeType.Absolute, Px(30)));
        footer.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        grid.Controls.Add(footer, 0, 2);
        grid.SetColumnSpan(footer, 2);
        status = Caption("在游戏内选「名册 → 偶像 → P演出」，播放想换角的离线 MV。", 9, false);
        status.Dock = DockStyle.Fill;
        status.ForeColor = UI.Dim;
        footer.Controls.Add(status, 0, 0);
        footer.SetColumnSpan(status, 2);
        var actions = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.RightToLeft, WrapContents = false, Margin = Padding.Empty };
        launch = Button("应用并开始游戏", true, delegate { Save(true, false); });
        apply = Button("应用搭配", !canLaunch, delegate { Save(false, false); });
        reset = Button("恢复原演出", false, delegate { Save(false, true); });
        back = Button("返回启动器", false, Close);
        animatedButtons = new RoundBtn[] { slotTrigger, targetTrigger, actorTrigger, costumeTrigger, hairTrigger, apply, launch, reset, back, wardrobe };
        footer.Controls.Add(back, 0, 1);
        actions.Controls.AddRange(new Control[] { launch, apply, reset });
        footer.Controls.Add(actions, 1, 1);

        frames.Tick += Frame;
        LoadCatalog(Path.Combine(root, "mitm", "live-cast-catalog.json"));
        ApplyTheme();
        RefreshButtons();
    }

    Entry Actor { get { return catalog != null && selectedActorIndex >= 0 ? catalog.actors[selectedActorIndex] : null; } }
    Entry Target { get { return replaceableActors.FirstOrDefault(a => a.id == selectedTarget); } }
    Entry Costume { get { return selectedCostumeIndex < 0 ? null : costumeChoices[selectedCostumeIndex]; } }
    Entry Hair { get { return selectedHairIndex < 0 ? null : hairChoices[selectedHairIndex]; } }
    ActorTrigger ActiveTrigger
    {
        get
        {
            if (activePicker == Picker.Slot) return slotTrigger;
            if (activePicker == Picker.Hair) return hairTrigger;
            if (activePicker == Picker.Target) return targetTrigger;
            if (activePicker == Picker.Costume) return costumeTrigger;
            return actorTrigger;
        }
    }
    int Px(float value) { return Math.Max(1, (int)Math.Round(value * density)); }
    Padding PagePadding(int top) { return new Padding(Px(48), Px(top), Px(48), Px(14)); }
    static Color SurfaceFill { get { return UI.Blend(UI.Card, UI.IsDark ? UI.Bg : Color.White, UI.IsDark ? .17f : .56f); } }

    Label Caption(string text, float size, bool bold)
    {
        var font = new Font(bold ? UI.TitleFace : UI.BodyFace,
            Px(size * 96f / 72), bold ? FontStyle.Bold : FontStyle.Regular, GraphicsUnit.Pixel);
        fonts.Add(font);
        return new Label { Text = text, ForeColor = UI.Text, AutoEllipsis = true,
            TextAlign = ContentAlignment.MiddleLeft, Font = font };
    }

    RoundBtn Button(string text, bool primary, Action action)
    {
        var button = new RoundBtn { Text = text, AccessibleName = text, Width = Px(148), Height = Px(41), Radius = 12, Density = density,
            BackColor = UI.Bg, ForeColor = primary ? (UI.IsDark ? UI.Bg : Color.White) : UI.Text,
            Fill = primary ? UI.Accent : UI.Card, FillHover = primary ? UI.AccentH : UI.GhostH, Stroke = UI.Border,
            Font = Font, Magnetic = primary };
        button.Click += delegate { action(); };
        return button;
    }

    ActorTrigger Trigger(string label, Action open)
    {
        var trigger = new ActorTrigger { Dock = DockStyle.Fill, Density = density, Radius = 12, Font = Font,
            AccessibleName = label, AccessibleRole = AccessibleRole.ButtonDropDown };
        trigger.Click += delegate { open(); };
        trigger.KeyDown += delegate(object sender, KeyEventArgs e) {
            if (e.KeyCode == Keys.F4 || e.Alt && e.KeyCode == Keys.Down) { open(); e.SuppressKeyPress = true; }
        };
        return trigger;
    }

    ActorTrigger AddPicker(TableLayoutPanel parent, int row, string text, Picker picker)
    {
        var label = Caption(text, 10, true);
        label.Dock = DockStyle.Fill;
        label.Margin = new Padding(Px(2), 0, 0, 0);
        parent.Controls.Add(label, 0, row);
        var trigger = Trigger(text, delegate { OpenPicker(picker); });
        trigger.Margin = new Padding(0, 0, 0, Px(3));
        parent.Controls.Add(trigger, 0, row + 1);
        return trigger;
    }

    void LoadCatalog(string path)
    {
        try
        {
            string[] saved = File.Exists(selection) ? File.ReadAllLines(selection) : new string[0];
            if (saved.Length > 0) appliedSelection = string.Join("\n", saved) + "\n";
            var read = new JavaScriptSerializer().Deserialize<Catalog>(File.ReadAllText(path, Encoding.UTF8));
            if (read == null || read.format != 1 || read.actors == null) throw new InvalidDataException();
            read.actors = read.actors.Where(a => a != null && !string.IsNullOrWhiteSpace(a.name) &&
                Part(a.body, "body") && Part(a.face, "face") && Part(a.hair, "hair")).ToArray();
            read.costumes = (read.costumes ?? new Entry[0]).Where(c => c != null &&
                !string.IsNullOrWhiteSpace(c.name) && !string.IsNullOrWhiteSpace(c.owner) &&
                Part(c.body, "body")).ToArray();
            read.hairstyles = (read.hairstyles ?? new Entry[0]).Where(h => h != null &&
                !string.IsNullOrWhiteSpace(h.name) && !string.IsNullOrWhiteSpace(h.owner) &&
                Part(h.hair, "hair") && h.hair.StartsWith("mdl_chr_" + h.owner + "-", StringComparison.Ordinal)).ToArray();
            if (read.actors.Length == 0) throw new InvalidDataException();
            catalog = read;
            replaceableActors = catalog.actors.Where(a => !a.story && a.id != null && Regex.IsMatch(a.id, @"\A[a-z0-9]{4}\z") &&
                a.face.StartsWith("mdl_chr_" + a.id + "-", StringComparison.Ordinal)).ToArray();

            if (saved.Length != 0 && saved[0].StartsWith("slot:", StringComparison.Ordinal))
            {
                for (int i = 0; i + 3 < saved.Length; i += 4)
                {
                    Match header = Regex.Match(saved[i], SlotHeader);
                    if (!header.Success) continue;
                    lineup[int.Parse(header.Groups[1].Value)] = SavedLineup(header.Groups[2].Value, saved, i + 1);
                }
            }
            else
            {
                int head = saved.Length == 4 && Regex.IsMatch(saved[0], @"\Atarget:[a-z0-9]{4}\z") ? 1 : 0;
                if (saved.Length == 3 + head)
                    lineup[1] = SavedLineup(head == 1 ? saved[0].Substring(7) : "", saved, head);
            }
            if (lineup.Count != 0)
            {
                appliedSelection = CastSelection();
                foreach (int slot in lineup.Keys.ToArray())
                {
                    selectedSlot = slot;
                    LoadSlot();
                    RememberSlot();
                }
                selectedSlot = lineup.Count == 0 ? 1 : lineup.Keys.First();
            }
        }
        catch (Exception ex)
        {
            if (!(ex is InvalidDataException || ex is IOException || ex is UnauthorizedAccessException || ex is ArgumentException || ex is InvalidOperationException)) throw;
            catalog = null;
            replaceableActors = new Entry[0];
        }
        LoadSlot();
    }

    static Lineup SavedLineup(string target, string[] saved, int start)
    {
        return new Lineup { Target = target, Body = saved[start], Face = saved[start + 1], Hair = saved[start + 2] };
    }

    void LoadSlot()
    {
        Lineup current;
        lineup.TryGetValue(selectedSlot, out current);
        selectedTarget = current == null ? "" : current.Target;
        selectedActorIndex = current == null || catalog == null ? -1 :
            Array.FindIndex(catalog.actors, a => a.face == current.Face);
        slotTrigger.Text = SlotLabel(selectedSlot);
        UpdateActorTrigger();
        UpdateTargetTrigger();
        UpdateCostumes(current == null ? null : current.Body);
        UpdateHair(current == null ? null : current.Hair);
        UpdateCastSummary();
    }

    sealed class ScrollableList : ListBox
    {
        internal event Action ViewChanged;
        int wheelRemainder;

        protected override CreateParams CreateParams
        {
            get
            {
                CreateParams parameters = base.CreateParams;
                parameters.Style &= ~0x00200000; // The picker draws its own vertical scrollbar.
                return parameters;
            }
        }

        internal int PageSize { get { return Math.Max(1, ClientSize.Height / ItemHeight); } }
        internal int LastPage { get { return Math.Max(0, Items.Count - PageSize); } }

        internal void ScrollTo(int index)
        {
            int top = Math.Max(0, Math.Min(LastPage, index));
            if (Items.Count != 0 && TopIndex != top) TopIndex = top;
        }

        protected override void WndProc(ref Message message)
        {
            if (message.Msg == 0x020A) // WM_MOUSEWHEEL
            {
                wheelRemainder += unchecked((short)(message.WParam.ToInt64() >> 16));
                int turns = wheelRemainder / 120;
                wheelRemainder %= 120;
                int lines = SystemInformation.MouseWheelScrollLines;
                if (turns != 0 && lines != 0 && LastPage > 0)
                    ScrollTo(TopIndex - turns * (lines < 0 ? PageSize : lines));
                message.Result = IntPtr.Zero;
                return;
            }
            base.WndProc(ref message);
            switch (message.Msg)
            {
                case 0x0005: // WM_SIZE
                case 0x0100: // WM_KEYDOWN
                case 0x0115: // WM_VSCROLL
                case 0x0186: // LB_SETCURSEL
                case 0x0197: // LB_SETTOPINDEX
                case 0x019E: // LB_SETCARETINDEX
                case 0x0201: // WM_LBUTTONDOWN
                case 0x0202: // WM_LBUTTONUP
                    if (ViewChanged != null) ViewChanged();
                    break;
            }
        }
    }

    sealed class PickerSurface : Panel
    {
        readonly LiveCastDialog page;

        internal PickerSurface(LiveCastDialog page)
        {
            this.page = page;
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint |
                ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            if (Width < 3 || Height < 3) return;
            e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
            using (GraphicsPath shape = UI.Round(new Rectangle(1, 1, Width - 3, Height - 3), page.Px(16)))
            using (var fill = new SolidBrush(SurfaceFill))
            using (var stroke = new Pen(UI.Border, page.density))
            {
                e.Graphics.FillPath(fill, shape);
                e.Graphics.DrawPath(stroke, shape);
            }
        }
    }

    sealed class ScrollRail : Control
    {
        readonly LiveCastDialog page;
        readonly ScrollableList list;
        int grabbedAt = -1;

        internal ScrollRail(LiveCastDialog page, ScrollableList list)
        {
            this.page = page;
            this.list = list;
            list.ViewChanged += delegate { Invalidate(); };
            TabStop = false;
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint |
                ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
        }

        Rectangle Thumb()
        {
            int track = Math.Max(1, Height - page.Px(12));
            int length = Math.Min(track, Math.Max(page.Px(28), track * list.PageSize / Math.Max(1, list.Items.Count)));
            double position = (double)list.TopIndex / Math.Max(1, list.LastPage);
            int y = (int)Math.Round((track - length) * position);
            return new Rectangle((Width - page.Px(4)) / 2, page.Px(6) + y, page.Px(4), length);
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            e.Graphics.Clear(SurfaceFill);
            if (list.LastPage == 0) return;
            e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
            Rectangle thumb = Thumb();
            using (GraphicsPath track = UI.Round(new Rectangle(thumb.X, page.Px(6), thumb.Width, Math.Max(1, Height - page.Px(12))), page.Px(2)))
            using (GraphicsPath handle = UI.Round(thumb, page.Px(2)))
            using (var background = new SolidBrush(UI.Border))
            using (var ink = new SolidBrush(UI.Blend(UI.Dim, UI.Accent, grabbedAt < 0 ? .1f : .8f)))
            {
                e.Graphics.FillPath(background, track);
                e.Graphics.FillPath(ink, handle);
            }
        }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            base.OnMouseDown(e);
            if (e.Button != MouseButtons.Left || list.LastPage == 0) return;
            Rectangle thumb = Thumb();
            grabbedAt = e.Y >= thumb.Top && e.Y < thumb.Bottom ? e.Y - thumb.Top : thumb.Height / 2;
            Capture = true;
            ScrollTo(e.Y);
            Invalidate();
        }

        protected override void OnMouseMove(MouseEventArgs e)
        {
            base.OnMouseMove(e);
            if (grabbedAt >= 0) ScrollTo(e.Y);
        }

        protected override void OnMouseUp(MouseEventArgs e)
        {
            base.OnMouseUp(e);
            if (e.Button == MouseButtons.Left) Capture = false;
        }

        protected override void OnMouseCaptureChanged(EventArgs e)
        {
            base.OnMouseCaptureChanged(e);
            if (!Capture)
            {
                grabbedAt = -1;
                Invalidate();
            }
        }

        void ScrollTo(int y)
        {
            int travel = Math.Max(1, Height - page.Px(12) - Thumb().Height);
            double progress = Math.Max(0, Math.Min(1, (y - page.Px(6) - grabbedAt) / (double)travel));
            list.ScrollTo((int)Math.Round(progress * list.LastPage));
        }
    }

    sealed class ActorTrigger : RoundBtn
    {
        protected override void PaintLabel(Graphics g, Rectangle bounds, Color color)
        {
            int gap = (int)Math.Round(14 * Density);
            bounds.X += gap;
            bounds.Width -= gap * 3;
            TextRenderer.DrawText(g, Text, Font, bounds, color, TextFormatFlags.Left | TextFormatFlags.SingleLine |
                TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
            float x = Width - gap * 1.3f, y = Height / 2f;
            using (var ink = new Pen(color, 1.4f * Density) { LineJoin = LineJoin.Round, StartCap = LineCap.Round, EndCap = LineCap.Round })
                g.DrawLines(ink, new[] { new PointF(x - 4 * Density, y - 2 * Density), new PointF(x, y + 2 * Density), new PointF(x + 4 * Density, y - 2 * Density) });
        }
    }

    string SlotLabel(int slot)
    {
        return "第 " + slot + " 位" + (lineup.ContainsKey(slot) ? " · 已搭配" : " · 原演出");
    }

    void OpenPicker(Picker picker)
    {
        if (catalog == null || actorMenu.Visible || (picker == Picker.Costume && Costume == null) ||
            (picker == Picker.Hair && Hair == null)) return;
        activePicker = picker;
        actors.AccessibleName = ActiveTrigger.AccessibleName;
        actors.BeginUpdate();
        try
        {
            actors.Items.Clear();
            if (picker == Picker.Slot)
            {
                for (int slot = 1; slot <= SlotCount; slot++) actors.Items.Add(SlotLabel(slot));
                actors.SelectedIndex = selectedSlot - 1;
            }
            else if (picker == Picker.Hair)
            {
                for (int i = 0; i < hairChoices.Length; i++) actors.Items.Add(ChoiceLabel(hairChoices, i));
                actors.SelectedIndex = selectedHairIndex;
            }
            else if (picker == Picker.Costume)
            {
                for (int i = 0; i < costumeChoices.Length; i++) actors.Items.Add(ChoiceLabel(costumeChoices, i));
                actors.SelectedIndex = selectedCostumeIndex;
            }
            else
            {
                bool target = picker == Picker.Target;
                actors.Items.Add(target ? "任意原出演者" : "使用原演出");
                foreach (Entry actor in target ? replaceableActors : catalog.actors) actors.Items.Add(ActorLabel(actor));
                actors.SelectedIndex = target ? Array.IndexOf(replaceableActors, Target) + 1 : selectedActorIndex + 1;
            }
        }
        finally { actors.EndUpdate(); }
        ActorTrigger trigger = ActiveTrigger;
        int height = Math.Min(8, actors.Items.Count) * actors.ItemHeight + Px(9) * 2;
        actorMenuHost.Size = actorMenu.Size = new Size(Math.Max(trigger.Width, Px(222)), height);
        using (GraphicsPath shape = UI.Round(new Rectangle(Point.Empty, actorMenu.Size), Px(16)))
        {
            Region old = actorMenu.Region;
            actorMenu.Region = new Region(shape);
            if (old != null) old.Dispose();
        }
        actorMenu.Show(trigger, new Point(0, trigger.Height + Px(5)));
        actors.Focus();
    }

    void CommitChoice(int index)
    {
        if (index < 0 || index >= actors.Items.Count) return;
        actorMenu.Close();
        ActiveTrigger.Focus();
        if (activePicker == Picker.Slot)
        {
            selectedSlot = index + 1;
            LoadSlot();
            RefreshButtons();
            return;
        }
        if (activePicker == Picker.Target)
        {
            selectedTarget = index == 0 ? "" : replaceableActors[index - 1].id;
            UpdateTargetTrigger();
        }
        else if (activePicker == Picker.Costume)
        {
            if (selectedCostumeIndex != index)
            {
                selectedCostumeIndex = index;
                UpdateCostumeTrigger();
                UpdateHair(null);
            }
        }
        else if (activePicker == Picker.Hair)
        {
            selectedHairIndex = index;
            UpdateHairTrigger();
        }
        else if (index - 1 != selectedActorIndex)
        {
            selectedActorIndex = index - 1;
            UpdateActorTrigger();
            UpdateCostumes(null);
            UpdateHair(null);
        }
        RememberSlot();
        slotTrigger.Text = SlotLabel(selectedSlot);
        RefreshButtons();
        UpdateCastSummary();
    }

    void RememberSlot()
    {
        if (Actor == null)
        {
            lineup.Remove(selectedSlot);
            return;
        }
        lineup[selectedSlot] = new Lineup {
            Target = selectedTarget, Body = Costume.body, Face = Actor.face, Hair = Hair.hair
        };
    }

    void UpdateActorTrigger()
    {
        actorTrigger.Text = Actor == null ? "请选择上台角色" : ActorLabel(Actor);
        actorTrigger.AccessibleDescription = actorTrigger.Text;
    }

    static string ActorLabel(Entry actor) { return actor.name + (actor.story ? "（剧情）" : ""); }

    void UpdateCostumes(string savedBody)
    {
        Entry actor = Actor;
        if (actor == null)
        {
            costumeChoices = new Entry[0];
            selectedCostumeIndex = -1;
        }
        else
        {
            var defaultCostume = new Entry { body = actor.body, name = "默认造型" };
            costumeChoices = new[] { defaultCostume }.Concat(catalog.costumes.Where(c => c.owner == actor.id))
                .GroupBy(c => c.body).Select(group => group.First()).ToArray();
            selectedCostumeIndex = Math.Max(0, Array.FindIndex(costumeChoices, c => c.body == savedBody));
        }
        UpdateCostumeTrigger();
    }

    static string ChoiceLabel(Entry[] choices, int index)
    {
        string name = choices[index].name;
        if (index == 0 || choices.Skip(1).Count(c => c.name == name) == 1) return name;
        int variant = choices.Skip(1).Take(index).Count(c => c.name == name);
        return name + "（款式 " + variant + "）";
    }

    void UpdateCostumeTrigger()
    {
        costumeTrigger.Text = Costume == null ? "请先选择上台角色" : ChoiceLabel(costumeChoices, selectedCostumeIndex);
        costumeTrigger.AccessibleDescription = costumeTrigger.Text;
    }

    void UpdateHair(string savedHair)
    {
        Entry actor = Actor;
        if (actor == null)
        {
            hairChoices = new Entry[0];
            selectedHairIndex = -1;
        }
        else
        {
            Entry[] owned = catalog.hairstyles.Where(h => h.owner == actor.id).ToArray();
            Entry matched = owned.FirstOrDefault(h => h.hair == Costume.hair);
            var standard = new Entry { hair = actor.hair, name = "角色默认发型" };
            var automatic = matched == null ? standard : new Entry {
                hair = matched.hair, name = "原配发型 · " + matched.name
            };
            hairChoices = new[] { automatic, standard }.Concat(owned).GroupBy(h => h.hair)
                .Select(group => group.First()).ToArray();
            selectedHairIndex = Math.Max(0, Array.FindIndex(hairChoices, h => h.hair == savedHair));
        }
        UpdateHairTrigger();
    }

    void UpdateHairTrigger()
    {
        hairTrigger.Text = Hair == null ? "请先选择上台角色" : ChoiceLabel(hairChoices, selectedHairIndex);
        hairTrigger.AccessibleDescription = hairTrigger.Text;
    }

    void UpdateTargetTrigger()
    {
        targetTrigger.Text = selectedTarget.Length == 0 ? "任意原出演者" : Target == null ? "请选择替换目标" : Target.name;
        targetTrigger.AccessibleDescription = targetTrigger.Text;
    }

    void DrawPickerItem(object sender, DrawItemEventArgs e)
    {
        bool highlighted = (e.State & DrawItemState.Selected) != 0;
        using (var background = new SolidBrush(SurfaceFill))
            e.Graphics.FillRectangle(background, e.Bounds);
        if (e.Index >= 0)
        {
            Rectangle bounds = e.Bounds;
            bounds.Inflate(-Px(2), -Px(2));
            if (highlighted)
            {
                e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
                using (GraphicsPath shape = UI.Round(bounds, Px(8)))
                using (var fill = new SolidBrush(UI.Blend(SurfaceFill, UI.Accent, .14f))) e.Graphics.FillPath(fill, shape);
            }
            bounds.Inflate(-Px(9), 0);
            TextRenderer.DrawText(e.Graphics, actors.GetItemText(actors.Items[e.Index]), Font, bounds, UI.Text,
                TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix | TextFormatFlags.SingleLine);
        }
    }

    internal void ApplyTheme()
    {
        BackColor = UI.Bg;
        ApplyColors(grid);
        foreach (RoundBtn button in animatedButtons)
        {
            bool primary = button == launch || button == apply && !canLaunch;
            button.Fill = primary ? UI.Accent : SurfaceFill;
            button.FillHover = primary ? UI.AccentH : UI.Blend(SurfaceFill, UI.Dim, .09f);
            button.ForeColor = primary ? (UI.IsDark ? UI.Bg : Color.White) : UI.Text;
            button.Stroke = UI.Border;
        }
        actors.BackColor = SurfaceFill;
        actorMenu.BackColor = SurfaceFill;
        actors.ForeColor = UI.Text;
        status.ForeColor = IsApplied ? UI.Ok : catalog == null ? UI.Bad : UI.Dim;
        Invalidate(true);
    }

    static void ApplyColors(Control parent)
    {
        foreach (Control control in parent.Controls)
        {
            control.BackColor = UI.Bg;
            control.ForeColor = UI.Text;
            ApplyColors(control);
        }
    }

    bool CanApply { get { return catalog != null && (lineup.Count > 0 || appliedSelection.Length > 0) &&
        lineup.Values.All(a => a.Target.Length == 0 || replaceableActors.Any(t => t.id == a.Target)); } }
    bool IsApplied { get { return CanApply && CastSelection() == appliedSelection; } }

    void RefreshButtons()
    {
        apply.Enabled = CanApply;
        launch.Enabled = canLaunch && CanApply;
        launch.Visible = canLaunch;
        reset.Enabled = appliedSelection.Length != 0 || lineup.Count > 0;
        actorTrigger.Enabled = targetTrigger.Enabled = slotTrigger.Enabled = catalog != null;
        hairTrigger.Enabled = hairChoices.Length > 1;
        costumeTrigger.Enabled = costumeChoices.Length > 1;
    }

    void Save(bool startGame, bool clear)
    {
        if (!clear && !CanApply) return;
        string value = clear ? "" : CastSelection();
        string temporary = selection + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(selection));
            File.WriteAllText(temporary, value, Encoding.ASCII);
            if (File.Exists(selection)) File.Replace(temporary, selection, null);
            else File.Move(temporary, selection);
            appliedSelection = value;
            if (clear)
            {
                lineup.Clear();
                LoadSlot();
            }
            RefreshButtons();
            UpdateCastSummary();
            if (clear) SetHint("已恢复原演出。重新播放 MV 后生效。", UI.Ok);
            if (startGame)
            {
                Action request = LaunchRequested;
                if (request != null) request();
                else DialogResult = DialogResult.OK;
            }
        }
        catch (IOException)
        {
            SetHint("保存失败。文件可能正在使用，请稍后重试。", UI.Bad);
        }
        catch (UnauthorizedAccessException)
        {
            SetHint("保存失败，启动器目录没有写入权限。", UI.Bad);
        }
        finally
        {
            try { if (File.Exists(temporary)) File.Delete(temporary); } catch (IOException) { } catch (UnauthorizedAccessException) { }
        }
    }

    string CastSelection()
    {
        var text = new StringBuilder();
        foreach (var item in lineup)
        {
            Lineup cast = item.Value;
            text.Append("slot:").Append(item.Key).Append(':').Append(cast.Target).Append('\n')
                .Append(cast.Body).Append('\n').Append(cast.Face).Append('\n').Append(cast.Hair).Append('\n');
        }
        return text.ToString();
    }

    void SetHint(string message, Color color)
    {
        status.Text = message;
        status.ForeColor = color;
    }

    void UpdateCastSummary()
    {
        selectedAt = clock.Elapsed.TotalSeconds;
        stage.AccessibleDescription = targetTrigger.Text + " → " + actorTrigger.Text;
        if (Costume != null) stage.AccessibleDescription += "，上台服装 " + costumeTrigger.Text;
        if (Hair != null) stage.AccessibleDescription += "，发型 " + hairTrigger.Text;
        if (catalog == null)
            SetHint("角色名册不可用，请先执行一次本地更新。", UI.Bad);
        else if (selectedTarget.Length > 0 && Target == null)
            SetHint("原出演者已不在名册中，请重新选择。", UI.Dim);
        else if (!CanApply)
            SetHint("选好表演者顺位和搭配后，点击「应用搭配」。", UI.Dim);
        else if (IsApplied)
            SetHint("已应用。请到游戏的「名册 → 偶像 → P演出」播放对应的离线 MV。", UI.Ok);
        else
            SetHint("已安排 " + lineup.Count + " 位表演者。点击「应用搭配」保存。", UI.Dim);
        stage.Invalidate();
    }

    protected override void OnShown(EventArgs e)
    {
        base.OnShown(e);
        if (TopLevel) WindowsAppearance.TitleBar(Handle);
        clock.Restart();
        if (animate && TopLevel) Opacity = .86;
        if (!(Parent is MainForm)) frames.Start();
    }

    void Frame(object sender, EventArgs args)
    {
        double t = clock.Elapsed.TotalSeconds, dt = Math.Min(.05, t - lastFrame);
        lastFrame = t;
        Advance(dt);
    }

    internal void RenderSnapshot(Bitmap image)
    {
        renderingSnapshot = true;
        try { DrawToBitmap(image, ClientRectangle); }
        finally { renderingSnapshot = false; }
    }

    internal void Advance(double dt)
    {
        double t = clock.Elapsed.TotalSeconds;
        Form host = TopLevel ? this : Parent as Form;
        if (!Visible || host != null && host.WindowState == FormWindowState.Minimized) return;
        foreach (RoundBtn button in animatedButtons) button.Advance(dt);
        if (!animate) return;
        if (TopLevel && (t < .22 || Opacity < 1)) Opacity = .86 + .14 * MotionProfile.Passage(t / .22);
        if (!TopLevel)
        {
            int top = 11 + (int)Math.Round(10 * (1 - MotionProfile.Passage(t / .24)));
            if (grid.Padding.Top != Px(top)) grid.Padding = PagePadding(top);
        }
        bool tracking = stage.Advance(dt);
        if (tracking || t < .38 || t - selectedAt < .44) stage.Invalidate();
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            frames.Dispose();
            actorMenu.Dispose();
        }
        base.Dispose(disposing);
        if (disposing) foreach (Font font in fonts) font.Dispose();
    }

    sealed class Preview : Control
    {
        readonly LiveCastDialog page;
        PointF pointer, pointerTarget;
        float spotlight;
        bool hovered;

        public Preview(LiveCastDialog page)
        {
            this.page = page;
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint |
                ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
        }

        protected override void OnMouseMove(MouseEventArgs e)
        {
            base.OnMouseMove(e);
            if (!page.animate || Width < 1 || Height < 1) return;
            hovered = true;
            pointerTarget = new PointF(2f * e.X / Width - 1, 2f * e.Y / Height - 1);
            if (spotlight < .01f) pointer = pointerTarget;
        }

        protected override void OnMouseLeave(EventArgs e)
        {
            base.OnMouseLeave(e);
            hovered = false;
            pointerTarget = PointF.Empty;
        }

        internal bool Advance(double elapsed)
        {
            float target = hovered ? 1 : 0;
            bool moving = Math.Abs(pointer.X - pointerTarget.X) + Math.Abs(pointer.Y - pointerTarget.Y) + Math.Abs(spotlight - target) > .002;
            pointer.X = moving ? MotionProfile.Follow(pointer.X, pointerTarget.X, elapsed, .075) : pointerTarget.X;
            pointer.Y = moving ? MotionProfile.Follow(pointer.Y, pointerTarget.Y, elapsed, .075) : pointerTarget.Y;
            spotlight = moving ? MotionProfile.Follow(spotlight, target, elapsed, .085) : target;
            return moving;
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.Clear(UI.Bg);
            if (Width < 40 || Height < 40) return;
            int inset = page.Px(22);
            g.SmoothingMode = SmoothingMode.AntiAlias;
            var panel = new Rectangle(1, 1, Width - 3, Height - 3);
            using (GraphicsPath shape = UI.Round(panel, page.Px(18)))
            using (var fill = new SolidBrush(SurfaceFill))
            using (var border = new Pen(UI.Border))
            {
                g.FillPath(fill, shape);
                DrawAtmosphere(g, shape, panel);
                g.DrawPath(border, shape);
            }

            DrawText(g, "登台安排", new Rectangle(inset, page.Px(13), Width - 2 * inset, page.Px(31)), 13, true, UI.Text);
            string state=page.IsApplied ? "已应用" : page.Actor==null ? "原演出" : "待应用";
            DrawText(g,state,new Rectangle(Width/2,page.Px(13),Width/2-inset,page.Px(31)),9,true,
                page.IsApplied ? UI.Ok : page.Actor==null ? UI.Dim : UI.Accent,true);

            int arrowWidth = page.Px(38);
            int column = (Width - 2 * inset - arrowWidth) / 2;
            if (column < page.Px(40) || Height < page.Px(152)) return;
            bool full=Height>=page.Px(310);
            int y=full ? Math.Min(page.Px(186),Height-page.Px(192)) :
                Math.Max(page.Px(51),(Height-page.Px(120))/2);
            if(full) DrawTicket(g,inset,y);
            var left = new Rectangle(inset, y, column, page.Px(63));
            var right = new Rectangle(left.Right + arrowWidth, y, column, left.Height);
            if (page.animate && !page.renderingSnapshot)
            {
                double elapsed = page.clock.Elapsed.TotalSeconds - page.selectedAt;
                right.Y += (int)Math.Round((1 - MotionProfile.Spring(elapsed / .31)) * page.Px(7));
            }
            string original = page.selectedTarget.Length == 0 ? "任意原出演者" : page.targetTrigger.Text;
            DrawRole(g, left, "原出演者", original, false);
            int centerX = left.Right + arrowWidth / 2, centerY = y + left.Height / 2;
            int tip = centerX + page.Px(8), tail = centerX - page.Px(8), barb = page.Px(5);
            using (var ink = new Pen(UI.Accent, page.density * 1.5f) { StartCap = LineCap.Round, EndCap = LineCap.Round })
            {
                g.DrawLine(ink, tail, centerY, tip, centerY);
                g.DrawLine(ink, tip - barb, centerY - barb, tip, centerY);
                g.DrawLine(ink, tip - barb, centerY + barb, tip, centerY);
            }
            DrawRole(g, right, "上台角色", page.Actor == null ? "未选择" : page.Actor.name, true);

            string detail = page.Target != null
                ? "「" + page.Target.name + "」出演时应用，自动匹配顺位。"
                : "应用到第 " + page.selectedSlot + " 位表演者。";
            if (Height >= y + page.Px(115))
            {
                int width = Width - 2 * inset;
                DrawText(g, detail, new Rectangle(inset, y + page.Px(71), width, page.Px(22)), 9, false, UI.Dim);
                int lineY=y+page.Px(103);
                if (Height>=y+page.Px(171)) {
                    using(var pen=new Pen(UI.Border,Math.Max(1,page.density))) {
                        pen.DashStyle=DashStyle.Dash;
                        g.DrawLine(pen,inset,lineY,Width-inset,lineY);
                    }
                    for(int i=0;i<2;i++) {
                        int top=lineY+page.Px(10+i*27);
                        DrawText(g,i==0 ? "服装" : "发型",new Rectangle(inset,top,page.Px(47),page.Px(22)),9,false,UI.Dim);
                        string value=page.Actor==null ? "沿用原演出" : i==0 ? page.costumeTrigger.Text : page.hairTrigger.Text;
                        DrawText(g,value,new Rectangle(inset+page.Px(49),top,width-page.Px(49),page.Px(22)),10,false,UI.Text,true);
                    }
                } else if(page.Actor!=null && Height>=y+page.Px(140)) {
                    DrawText(g,page.costumeTrigger.Text+"  /  "+page.hairTrigger.Text,
                        new Rectangle(inset,lineY,width,page.Px(22)),9,false,UI.Text);
                }
            }
        }

        void DrawTicket(Graphics g, int inset, int bottom) {
            int start=page.Px(48), available=bottom-start;
            if(available<page.Px(60))return;
            int center=start+available/2-page.Px(3);
            float size=Math.Min(page.Px(79),available*.73f);
            var state=g.Save();
            g.TranslateTransform(inset+pointer.X*page.Px(3),center+pointer.Y*page.Px(2));
            using(var font=new Font(UI.UprightLatin,size,FontStyle.Bold,GraphicsUnit.Pixel))
            using(var ink=new SolidBrush(UI.Text))
            using(var format=new StringFormat(StringFormat.GenericTypographic) { LineAlignment=StringAlignment.Center }) {
                int index=page.selectedSlot;
                string slot=index.ToString("00");
                g.DrawString(slot,font,ink,new PointF(0,0),format);
                float edge=g.MeasureString(slot,font,2000,format).Width;
                g.TranslateTransform(edge+page.Px(16),0);
                using(var accent=new Pen(UI.Accent,page.Px(5)))
                    g.DrawLine(accent,0,-size*.14f,size*.73f,-size*.322f);
                using(var tag=new Font(UI.UprightLatin,page.Px(12),FontStyle.Bold,GraphicsUnit.Pixel))
                    g.DrawString("STAGE",tag,ink,new PointF(0,size*.18f),format);
            }
            g.Restore(state);
            if(Width>=page.Px(325)) {
                var pattern=new int[]{1,2,1,4,2,1,3,1,1,2,4,2,1,1,3,2,1,4,1,1};
                int right=Width-inset-page.Px(3),h=page.Px(29);
                using(var ink=new SolidBrush(UI.Blend(UI.Text,SurfaceFill,.28f)))
                    foreach(int band in pattern) {
                        right-=page.Px(band);
                        g.FillRectangle(ink,right,center-h/2,page.Px(band),h);
                        right-=page.Px(2);
                    }
            }
        }
        void DrawRole(Graphics g, Rectangle bounds, string label, string actor, bool incoming)
        {
            using (GraphicsPath card = UI.Round(bounds, page.Px(11)))
            using (var fill = new SolidBrush(UI.Blend(SurfaceFill, incoming ? UI.Accent : UI.Dim, incoming ? .13f : .07f)))
                g.FillPath(fill, card);
            bounds.Inflate(-page.Px(10), 0);
            DrawText(g, label, new Rectangle(bounds.X, bounds.Y + page.Px(6), bounds.Width, page.Px(19)), 9, false, UI.Dim);
            DrawText(g, actor, new Rectangle(bounds.X, bounds.Y + page.Px(25), bounds.Width, page.Px(29)), 11, true, UI.Text);
        }

        void DrawAtmosphere(Graphics g, GraphicsPath shape, Rectangle panel)
        {
            GraphicsState state = g.Save();
            g.SetClip(shape, CombineMode.Intersect);
            float span = Math.Min(panel.Width, panel.Height);
            using (var orbit = new Pen(Color.FromArgb(UI.IsDark ? 29 : 20, UI.Accent), page.Px(1)))
            {
                g.DrawEllipse(orbit, panel.Right - span * .72f + pointer.X * page.Px(7), -span * .32f + pointer.Y * page.Px(7), span, span);
                g.DrawEllipse(orbit, panel.Right - span * .53f + pointer.X * page.Px(11), -span * .17f + pointer.Y * page.Px(15), span * .77f, span * .77f);
            }
            if (spotlight > .004f)
            {
                PointF center = new PointF((pointer.X + 1) * Width / 2, (pointer.Y + 1) * Height / 2);
                float radius = Math.Max(page.Px(120), span * .42f);
                using (var circle = new GraphicsPath())
                {
                    circle.AddEllipse(center.X - radius, center.Y - radius, radius * 2, radius * 2);
                    using (var glow = new PathGradientBrush(circle))
                    {
                        glow.CenterPoint = center;
                        glow.CenterColor = Color.FromArgb((int)((UI.IsDark ? 76 : 48) * spotlight), UI.Accent);
                        glow.SurroundColors = new[] { Color.FromArgb(0, UI.Accent) };
                        g.FillPath(glow, circle);
                    }
                }
            }
            g.Restore(state);
        }

        void DrawText(Graphics g, string message, Rectangle bounds, float size, bool bold, Color color, bool right = false)
        {
            using (Font font = new Font(bold ? UI.TitleFace : UI.BodyFace, page.Px(size * 96f / 72),
                bold ? FontStyle.Bold : FontStyle.Regular, GraphicsUnit.Pixel))
                TextRenderer.DrawText(g, message, font, bounds, color,
                    (right ? TextFormatFlags.Right : TextFormatFlags.Left) |
                    TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
        }

    }
}
