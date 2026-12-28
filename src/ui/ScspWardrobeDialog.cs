using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Web.Script.Serialization;
using System.Windows.Forms;

sealed partial class ScspWardrobeDialog : Form
{
    public sealed class Card {
        public string id { get; set; }
        public int character { get; set; }
        public string name { get; set; }
        public string costume { get; set; }
        public bool body { get; set; }
        public bool face { get; set; }
        public bool hair { get; set; }
        public int slots { get; set; }
    }
    public sealed class Alias {
        public string name { get; set; }
        public string title { get; set; }
        public int id { get; set; }
    }
    public sealed class Look {
        public string performer { get; set; }
        public int character { get; set; }
        public bool unlisted { get; set; }
        public bool retained { get; set; }
        public bool modelOnly { get; set; }
        public int? styleOwner { get; set; }
        public string[] modules { get; set; }
        public string reason { get; set; }
        public string costume { get; set; }
        public string module { get; set; }
        public string status { get; set; }
        public string[] missing { get; set; }
        public string[] omitted { get; set; }
        public Alias[] aliases { get; set; }
        public Card card { get; set; }
        public bool Person;
        public string Terms;
        public bool Ready { get { return status == "ready" && card != null && card.body &&
            Regex.IsMatch(card.id ?? "", @"\Arig_[A-Za-z0-9_-]{1,60}\z"); } }
        public bool Producer { get { return !Person && status=="incompatible" && character==91 &&
            Regex.IsMatch(module ?? "", @"\Am_dress_[0-9]{4,6}_91pm[a-z0-9_]+\z"); } }
        // A fitting model supplies the face, not the identity of the wearer.
        // Only describe a specific hairstyle when its module agrees with the index.
        int? FittingStyle {
            get {
                if (!modelOnly || !Ready || !styleOwner.HasValue || modules==null || modules.Length<3 ||
                    modules[0]!="m_head_"+character.ToString("00") || modules[2]!=module ||
                    !(modules[1] ?? "").StartsWith("m_hair_"+styleOwner.Value.ToString("00")+"_",StringComparison.Ordinal))
                    return null;
                return styleOwner;
            }
        }
        public string Name {
            get {
                if (Producer) return "制作人";
                if (!modelOnly) return !String.IsNullOrWhiteSpace(performer) ? performer : (Ready ? card.name : "") ?? "";
                int? style=FittingStyle;
                if (!style.HasValue) return "通用试穿";
                return style==character ? "试穿模特 "+character.ToString("00") : style.Value.ToString("00")+" 号发型试穿";
            }
        }
        public string FittingNote {
            get {
                if (!modelOnly || !Ready) return "";
                int? style=FittingStyle;
                if (!style.HasValue) return "服装归属未确认";
                return style==character ? character.ToString("00")+" 号头部和发型" :
                    "借用 "+character.ToString("00")+" 号头部";
            }
        }
        public void BuildTerms() {
            Terms=Name+" "+Title+" "+module+" "+FittingNote+" "+reason+" "+
                String.Join(" ",(aliases ?? new Alias[0]).Select(a=>a.id+" "+a.name+" "+a.title));
            int? style=FittingStyle;
            if (style.HasValue) {
                string id=style.Value.ToString("00");
                // Preserve searches by the old SCSP number without indexing
                // the borrowed face's name as the owner of the costume.
                Terms+=" SCSP "+id+" 发型 "+id+" m_hair_"+id+" m_head_"+character.ToString("00");
            }
        }
        public bool Matches(string query) {
            return String.IsNullOrEmpty(query) || Terms.IndexOf(query,StringComparison.OrdinalIgnoreCase)>=0;
        }
        public string Title { get { return Person ? "人物卡" : costume ?? ""; } }
        public override string ToString() { return Name + "   " + Title; }
    }
    public sealed class Index {
        public Look[] outfits { get; set; }
        public Card[] cards { get; set; }
        public int ready { get; set; }
        public int models { get; set; }
    }
    public sealed class Progress {
        public string state { get; set; }
        public int total { get; set; }
        public int done { get; set; }
        public int pid { get; set; }
        public string message { get; set; }
    }
    public sealed class Master {
        public LiveCastDialog.Entry[] data { get; set; }
    }
    sealed class Base {
        public string Id, Label, Head, Body;
        public GakuStageClient.Actor Actor;
        public override string ToString() { return Label; }
    }
    const string AppHash = "76090810e984ac7a178f11a11c83733f8ed3c575f64a95c3a5b667db172edba8";
    const string PythonHash = "7c2fc2b303a4ee3cc14cc17b47bc6e8bca98c78792edd123b846a560da44b203";
    readonly string root, desktop, statePath;
    readonly float scale;
    readonly bool autoSync;
    readonly List<Font> fonts = new List<Font>();
    readonly List<RoundBtn> buttons = new List<RoundBtn>();
    readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = 32 * 1024 * 1024 };
    readonly List<Look> rows = new List<Look>();
    sealed class CachedIcon {
        public Image Picture;
        public string Stamp, Source;
    }
    readonly Dictionary<string, CachedIcon> icons = new Dictionary<string, CachedIcon>();
    readonly ComboBox filter = new WardrobeSelect(), target = new WardrobeSelect(), parts = new WardrobeSelect();
    readonly TextBox search = new TextBox();
    readonly ListBox list = new ListBox();
    readonly Timer refresh = new Timer { Interval = 1400 }, frames = new Timer { Interval = 20 };
    readonly Label status, name, subtitle, count, total;
    readonly Stage preview;
    Control viewport;
    MethodInfo selectModel;
    string viewError = "";
    const string Guide = "拖动旋转   ·   滚轮缩放   ·   双击回正";
    readonly RoundBtn save, scan, more, browse, apply, restore;
    readonly Dictionary<int, int> wardrobeCounts = new Dictionary<int, int>();
    bool filling, automaticFilter;
    int ownerId, returnTop, returnGroup;
    string returnSearch = "";
    Look returnItem;
    readonly Color surface = UI.Blend(UI.Card, UI.IsDark ? UI.Bg : Color.White, UI.IsDark ? .14f : .52f);
    readonly Font strong, small;
    DateTime lastRead;
    Process worker;
    string feedback = "";
    int size(int px) { return Math.Max(1, (int)Math.Round(px * scale)); }
    Font Face(float px, bool bold) {
        var f = UI.PixelFont(px, bold, scale);
        fonts.Add(f);
        return f;
    }
    Label Caption(string title, float px, bool bold, Color color) {
        return new Label { Text = title, AutoEllipsis = true, Margin = Padding.Empty, TextAlign = ContentAlignment.MiddleLeft,
            Dock = DockStyle.Fill, Font = Face(px, bold), ForeColor = color, BackColor = Color.Transparent };
    }
    RoundBtn ButtonFor(string text, Action click, bool primary) {
        var button = new RoundBtn { Text = text, AccessibleName = text, Density = scale, Radius = 9,
            Dock = DockStyle.Fill, BackColor = UI.Bg, ForeColor = primary ? (UI.IsDark ? UI.Bg : Color.White) : UI.Text,
            Fill = primary ? UI.Accent : surface, FillHover = primary ? UI.AccentH : UI.GhostH, Stroke = UI.Border,
            Font = strong, Magnetic = primary, Margin = new Padding(size(3), size(4), size(3), size(4)) };
        button.Click += delegate { click(); };
        buttons.Add(button);
        return button;
    }
    TableLayoutPanel Grid(int[] columns, int[] heights) {
        var panel = new TableLayoutPanel { Dock = DockStyle.Fill, Margin = Padding.Empty, BackColor = UI.Bg,
            ColumnCount = columns.Length, RowCount = heights.Length };
        foreach (int n in columns) panel.ColumnStyles.Add(new ColumnStyle(n == 0 ? SizeType.Percent : SizeType.Absolute, n == 0 ? 100 : size(n)));
        foreach (int n in heights) panel.RowStyles.Add(new RowStyle(n == 0 ? SizeType.Percent : SizeType.Absolute, n == 0 ? 100 : size(n)));
        return panel;
    }
    void Setup(ComboBox combo, string label, params string[] choices) {
        combo.AccessibleName = label;
        combo.DropDownStyle = ComboBoxStyle.DropDownList;
        combo.Dock = DockStyle.Fill;
        combo.Font = Font;
        combo.DrawMode = DrawMode.OwnerDrawFixed;
        combo.ItemHeight = size(27);
        combo.DrawItem += delegate(object sender, DrawItemEventArgs e) {
            if (e.Index < 0 || e.Index >= combo.Items.Count) return;
            bool picked = (e.State & DrawItemState.Selected) != 0 && (e.State & DrawItemState.ComboBoxEdit) == 0;
            using (var ink = new SolidBrush(picked ? UI.Blend(surface, UI.Accent, .16f) : surface))
                e.Graphics.FillRectangle(ink, e.Bounds);
            TextRenderer.DrawText(e.Graphics, combo.Items[e.Index].ToString(), Font, e.Bounds, UI.Text,
                TextFormatFlags.Left | TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis |
                TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix);
        };
        combo.FlatStyle = FlatStyle.Flat;
        combo.BackColor = surface;
        combo.ForeColor = UI.Text;
        combo.Margin = new Padding(0, size(6), 0, 0);
        combo.Items.AddRange(choices);
        if (combo.Items.Count > 0) combo.SelectedIndex = 0;
    }
    public ScspWardrobeDialog(string basePath, float density, bool automatic, string initialTarget = "") {
        root = basePath;
        autoSync = automatic;
        var screen = Screen.FromPoint(Cursor.Position).WorkingArea;
        scale = Math.Max(.68f, Math.Min(density, Math.Min((screen.Width - 54) / 1080f, (screen.Height - 72) / 740f)));
        string file = Path.Combine(root, "wardrobe", "gakuactors-path.txt");
        desktop = Path.Combine(root, "GakuActors");
        if (File.Exists(file)) {
            string candidate = ReadText(file).Trim();
            if (Regex.IsMatch(candidate, @"\A[A-Za-z]:[\\/]")) desktop = Path.GetFullPath(candidate);
        }
        statePath = Path.Combine(Path.GetDirectoryName(desktop), "ScspIndex");
        Text = "闪耀色彩衣橱";
        AutoScaleMode = AutoScaleMode.None;
        ShowInTaskbar = automatic;
        MinimizeBox = true;
        StartPosition = FormStartPosition.CenterParent;
        BackColor = UI.Bg;
        ForeColor = UI.Text;
        Font = Face(10, false);
        strong = Face(10, true);
        small = Face(9, false);
        ClientSize = new Size(size(1080), size(740));
        MinimumSize = SizeFromClientSize(new Size(size(874), size(595)));
        var layout = Grid(new[] { 375, 0 }, new[] { 77, 0, 70 });
        layout.Padding = new Padding(size(26), size(4), size(26), size(12));
        Controls.Add(layout);
        var top = Grid(new[] { 0, 296, 108, 96 }, new[] { 0 });
        layout.Controls.Add(top, 0, 0);
        layout.SetColumnSpan(top, 2);
        var title = Caption("闪耀色彩衣橱", 22, true, UI.Text);
        title.Padding = new Padding(size(13), 0, 0, 0);
        title.Paint += delegate(object sender, PaintEventArgs e) {
            using (var brush = new SolidBrush(UI.Accent)) e.Graphics.FillRectangle(brush, 0, (title.Height-size(29))/2, size(4), size(29));
        };
        top.Controls.Add(title, 0, 0);
        connection = Caption("本地预览", 10, true, UI.Dim);
        connection.TextAlign = ContentAlignment.MiddleRight;
        connection.Padding = new Padding(0,0,size(13),0);
        top.Controls.Add(connection, 1, 0);
        scan = ButtonFor("同步衣橱", delegate { BeginSync(null); }, false);
        more = ButtonFor("更多  ▾", ShowOptions, false);
        scan.Margin = more.Margin = new Padding(size(6), size(18), 0, size(18));
        top.Controls.Add(scan, 2, 0);
        top.Controls.Add(more, 3, 0);

        var left = Grid(new[] { 0 }, new[] { 47, 0, 30 });
        left.Margin = new Padding(0, 0, size(22), 0);
        layout.Controls.Add(left, 0, 1);
        var controls = Grid(new[] { 104, 0 }, new[] { 0 });
        left.Controls.Add(controls, 0, 0);
        Setup(filter, "筛选", "人物", "服装", "全部", "待检查", "可演出");
        filter.Margin = Padding.Empty;
        controls.Controls.Add(filter, 0, 0);
        var field = new Panel { BackColor = surface, Dock = DockStyle.Fill, Margin = new Padding(size(9), 0, 0, size(13)),
            Padding = new Padding(size(33), size(7), size(8), 0) };
        search.Dock = DockStyle.Fill;
        search.BorderStyle = BorderStyle.None;
        search.Font = Font;
        search.ForeColor = UI.Text;
        search.BackColor = surface;
        search.AccessibleName = "搜索人物、服装或编号";
        field.Controls.Add(search);
        search.HandleCreated += delegate { SetCue(search.Handle, 0x1501, new IntPtr(1), "搜索名字、服装或编号"); };
        field.Paint += delegate(object sender, PaintEventArgs e) {
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.Clear(UI.Bg);
            PaintField(g, field.ClientRectangle, surface, search.Focused, scale);
            using (var pen = new Pen(search.Focused ? UI.Accent : UI.Dim, Math.Max(1.25f, 1.6f*scale))) {
                g.DrawEllipse(pen, size(11), size(10), size(10), size(10));
                g.DrawLine(pen, size(20), size(19), size(24), size(23));
            }
        };
        search.GotFocus += delegate { field.Invalidate(); };
        search.LostFocus += delegate { field.Invalidate(); };
        field.Click += delegate { search.Focus(); };
        controls.Controls.Add(field, 1, 0);
        list.DrawMode = DrawMode.OwnerDrawFixed;
        list.ItemHeight = size(67);
        list.IntegralHeight = false;
        list.Dock = DockStyle.Fill;
        list.BorderStyle = BorderStyle.None;
        list.AccessibleName = "人物与服装列表";
        list.BackColor = surface;
        list.DrawItem += DrawRow;
        list.Margin = Padding.Empty;
        left.Controls.Add(list, 0, 1);
        count = Caption("", 9, false, UI.Dim);
        left.Controls.Add(count, 0, 2);

        var right = Grid(new[] { 0 }, new[] { 0, 41, 24, 46 });
        layout.Controls.Add(right, 1, 1);
        preview = new Stage(scale) { Dock = DockStyle.Fill, BackColor = surface, Margin = Padding.Empty, Cursor = Cursors.Hand };
        preview.CloseUp = true;
        right.Controls.Add(preview, 0, 0);
        name = Caption("", 16, true, UI.Text);
        subtitle = Caption("", 9, false, UI.Dim);
        var heading = Grid(new[] { 0, 146 }, new[] { 41, 24 });
        right.Controls.Add(heading, 0, 1);
        right.SetRowSpan(heading, 2);
        heading.Controls.Add(name, 0, 0);
        heading.Controls.Add(subtitle, 0, 1);
        browse = ButtonFor("她的服装", BrowseOutfits, false);
        browse.Margin = new Padding(size(6), size(14), 0, size(13));
        heading.Controls.Add(browse, 1, 0);
        heading.SetRowSpan(browse, 2);
        var settings = Grid(new[] { 74, 0, 79, 131 }, new[] { 0 });
        right.Controls.Add(settings, 0, 3);
        targetLabel = Caption("学园角色", 10, true, UI.Text);
        settings.Controls.Add(targetLabel, 0, 0);
        Setup(target, "学园角色");
        settings.Controls.Add(target, 1, 0);
        settings.Controls.Add(Caption("    替换", 10, true, UI.Text), 2, 0);
        Setup(parts, "替换部位", "全套", "仅衣服", "仅脸部", "仅发型");
        settings.Controls.Add(parts, 3, 0);

        var footer = Grid(new[] { 0, 120, 94, 165 }, new[] { 0 });
        footer.Margin = new Padding(0, size(6), 0, 0);
        footer.Paint += delegate(object sender, PaintEventArgs e) {
            using(var edge = new Pen(UI.Border, Math.Max(1, scale)))
                e.Graphics.DrawLine(edge, 0, 0, footer.Width, 0);
        };
        footer.Padding = new Padding(0, size(10), 0, 0);
        layout.Controls.Add(footer, 0, 2);
        layout.SetColumnSpan(footer, 2);
        var info = Grid(new[] { 0 }, new[] { 25, 0 });
        footer.Controls.Add(info, 0, 0);
        total = Caption("", 10, true, UI.Text);
        status = Caption("", 9, false, UI.Dim);
        info.Controls.Add(total, 0, 0);
        info.Controls.Add(status, 0, 1);
        save = ButtonFor("保存搭配", SaveLook, false);
        restore = ButtonFor("还原", delegate { UseLook(true); }, false);
        apply = ButtonFor("应用到游戏", delegate { UseLook(false); }, true);
        footer.Controls.Add(save, 1, 0);
        footer.Controls.Add(restore, 2, 0);
        footer.Controls.Add(apply, 3, 0);

        filter.SelectedIndexChanged += delegate {
            if (filling) return;
            automaticFilter=false;
            if (ownerId > 0 && filter.SelectedIndex != 5) EndBrowse();
            FilterRows();
        };
        search.TextChanged += delegate {
            if (filling) return;
            int group=SearchGroup(search.Text.Trim());
            if (group!=filter.SelectedIndex) {
                filter.SelectedIndex=group;
                automaticFilter=group!=0;
            }
            else FilterRows();
        };
        list.SelectedIndexChanged += delegate { if (!filling) SelectItem(); };
        list.MouseDoubleClick += delegate(object sender, MouseEventArgs ev) {
            if (ev.Button == MouseButtons.Left && list.IndexFromPoint(ev.Location) >= 0 &&
                Selected != null && Selected.Person) BrowseOutfits();
        };
        list.KeyDown += delegate(object sender, KeyEventArgs ev) {
            if (ev.KeyCode == Keys.Enter && Selected != null && Selected.Person) {
                BrowseOutfits();
                ev.SuppressKeyPress = true;
            }
        };
        parts.SelectedIndexChanged += delegate {
            SelectItem();
            feedback = parts.SelectedIndex > 0 ? "这里展示整套造型。应用时只换所选部位。" : "";
            if (feedback != "") status.Text = feedback;
        };
        frames.Tick += delegate { foreach (var b in buttons) b.Advance(.020); };
        refresh.Tick += delegate { UpdateProgress(); };
        ReadTargets(initialTarget);
        originalTargets = target.Items.Cast<Base>().ToArray();
        preferred = target.SelectedItem as Base;
        target.SelectedIndexChanged += delegate { if (!changingStage) UpdateActions(); };
        ReadModels();
        status.Text = Guide;
        Shown += delegate {
            WindowsAppearance.TitleBar(Handle);
            AttachViewport();
            if (automatic) { frames.Start(); refresh.Start(); BeginSync(null); ConnectStage(); }
        };
        KeyPreview = true;
        KeyDown += delegate(object sender, KeyEventArgs ev) {
            if (ev.Control && ev.KeyCode == Keys.F) { search.Focus(); search.SelectAll(); ev.SuppressKeyPress = true; }
            else if (ev.KeyCode == Keys.Escape && !target.DroppedDown && !filter.DroppedDown && !parts.DroppedDown) {
                if (waitingLook != null) CancelNext("已取消下场换人");
                else if (search.TextLength > 0) search.Clear();
                else if (ownerId > 0) BrowseOutfits();
                else Close();
                ev.SuppressKeyPress = true;
            }
        };
    }

    [System.Runtime.InteropServices.DllImport("user32.dll", EntryPoint="SendMessageW", CharSet=System.Runtime.InteropServices.CharSet.Unicode)]
    static extern IntPtr SetCue(IntPtr control, uint msg, IntPtr wParam, string text);
    static void PaintField(Graphics g, Rectangle area, Color fill, bool focus, float zoom) {
        g.SmoothingMode = SmoothingMode.AntiAlias;
        using (var box = UI.Round(new RectangleF(.65f,.65f,area.Width-1.3f,area.Height-1.3f), 8*zoom))
        using (var ink = new SolidBrush(fill))
        using (var edge = new Pen(focus ? UI.Accent : UI.Border, Math.Max(1f,zoom))) {
            g.FillPath(ink,box);
            g.DrawPath(edge,box);
        }
    }
    sealed class WardrobeSelect : ComboBox {
        public WardrobeSelect() {
            SetStyle(ControlStyles.UserPaint|ControlStyles.OptimizedDoubleBuffer|ControlStyles.ResizeRedraw,true);
            Cursor=Cursors.Hand;
        }
        protected override void OnPaint(PaintEventArgs e) {
            var g=e.Graphics;
            float z=ItemHeight/27f;
            g.Clear(UI.Bg);
            PaintField(g, ClientRectangle, BackColor, Focused || DroppedDown, z);
            var text=new Rectangle((int)(10*z),0,Width-(int)(34*z),Height);
            TextRenderer.DrawText(g,Text,Font,text,ForeColor,TextFormatFlags.VerticalCenter|TextFormatFlags.NoPrefix|
                TextFormatFlags.SingleLine|TextFormatFlags.EndEllipsis);
            float x=Width-15*z,y=Height/2f;
            using(var pen=new Pen(UI.Dim, Math.Max(1.2f,z*1.3f)))
                g.DrawLines(pen,new []{new PointF(x-4*z,y-1.75f*z),new PointF(x,y+2*z),new PointF(x+4*z,y-1.75f*z)});
        }
        protected override void OnGotFocus(EventArgs e) { base.OnGotFocus(e); Invalidate(); }
        protected override void OnLostFocus(EventArgs e) { base.OnLostFocus(e); Invalidate(); }
        protected override void OnSelectedIndexChanged(EventArgs e) { base.OnSelectedIndexChanged(e); Invalidate(); }
    }
    static string Hex(Color c) { return String.Format("#{0:X2}{1:X2}{2:X2}",c.R,c.G,c.B); }
    void AttachViewport() {
        if (viewport!=null || IsDisposed) return;
        string dll=Path.Combine(root, "wardrobe", "viewer", "ScspViewport.dll");
        if (!File.Exists(dll)) { status.Text=viewError="未安装 3D 组件，当前显示人物头像"; return; }
        try {
            var theme=json.Serialize(new {paper=Hex(surface),ink=Hex(UI.Text),sub=Hex(UI.Dim),
                red=Hex(UI.Accent),line=Hex(UI.Border),hint=Hex(UI.IsDark ? UI.Card : Color.White)});
            Action<string> report=delegate(string message) {
                if (IsDisposed || Disposing) return;
                viewError=message;
                if (message.Length>0) status.Text=message;
                else {
                    list.Invalidate();
                    if(feedback.Length==0) status.Text=Guide;
                }
            };
            var type=Assembly.LoadFrom(dll).GetType("ScspViewport",true);
            selectModel=type.GetMethod("SelectCard");
            viewport=(Control)Activator.CreateInstance(type,new object[]{desktop,theme,report});
            preview.Controls.Add(viewport);
            viewport.CreateControl();
            SelectItem();
        } catch (Exception ex) {
            if (viewport!=null) viewport.Dispose();
            viewport=null;
            viewError=status.Text="3D 预览未启动    "+ex.GetBaseException().Message;
        }
    }
    static string ReadText(string path) {
        using (FileStream stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
        using (var reader = new StreamReader(stream, Encoding.UTF8)) {
            if (stream.Length > 32 * 1024 * 1024) throw new InvalidDataException("衣橱清单过大");
            return reader.ReadToEnd();
        }
    }
    void ReadTargets(string initial) {
        try {
            string data = Path.Combine(root, "mitm");
            var master = json.Deserialize<LiveCastDialog.Catalog>(ReadText(Path.Combine(data, "live-cast-catalog.json")));
            var bodies = json.Deserialize<Master>(ReadText(Path.Combine(data, "masterTrans", "Costume.json"))).data.Select(x => x.id).ToArray();
            var heads = json.Deserialize<Master>(ReadText(Path.Combine(data, "masterTrans", "CostumeHead.json"))).data.Select(x => x.id).ToArray();
            foreach (var item in master.actors) {
                if (item.story || !Regex.IsMatch(item.id ?? "", "^[a-z0-9]{4}$")) continue;
                var body = bodies.FirstOrDefault(x => x == item.id + "-cstm-0000") ??
                    bodies.FirstOrDefault(x => x.StartsWith(item.id + "-cstm-", StringComparison.Ordinal));
                var head = heads.FirstOrDefault(x => x == "costume_head_" + body) ??
                    heads.FirstOrDefault(x => x.StartsWith("costume_head_" + item.id + "-cstm-", StringComparison.Ordinal));
                if (head == null || body == null) continue;
                int idx = target.Items.Add(new Base { Id = item.id, Label = item.name, Body = body, Head = head });
                if (item.id == initial) target.SelectedIndex = idx;
            }
            if (target.Items.Count > 0 && target.SelectedIndex == -1) target.SelectedIndex = 0;
        } catch (Exception) { status.Text = "请检查学园角色与服装目录"; }
    }
    void ReadModels() {
        try {
            var fresh = new List<Look>();
            string roster = Path.Combine(desktop, "local-scsp.json");
            string wardrobe = Path.Combine(desktop, "local-wardrobe.json");
            if (File.Exists(roster))
                foreach (Card c in json.Deserialize<Index>(ReadText(roster)).cards ?? new Card[0])
                    fresh.Add(new Look { card = c, performer = c.name, module = c.costume, character = c.character, Person = true, status = "ready" });
            int people = fresh.Count;
            if (File.Exists(wardrobe)) {
                DateTime version = File.GetLastWriteTimeUtc(wardrobe);
                var index = json.Deserialize<Index>(ReadText(wardrobe));
                if (index.outfits != null) fresh.AddRange(index.outfits.OrderBy(x => x.Ready ? 0 : 1));
                lastRead = version;
            }
            foreach (Look x in fresh) x.BuildTerms();
            rows.Clear(); rows.AddRange(fresh);
            wardrobeCounts.Clear();
            foreach (var group in rows.Where(x => !x.Person && x.Ready && !x.modelOnly).GroupBy(x => x.character))
                wardrobeCounts[group.Key] = group.Count();
            if (people == 0 && filter.SelectedIndex == 0) filter.SelectedIndex = 1;
            ReadLiveIndex();
            UpdateLiveSummary();
            FilterRows();
        } catch (Exception) { status.Text = "清单读取失败，已保留当前列表"; }
    }
    Look Selected { get { return list.SelectedItem as Look; } }
    int SearchGroup(string query) {
        // Re-evaluate auto-selected groups as the user types (e.g. 0000
        // and 0004 share a prefix), while respecting a manual scope.
        int current=filter.SelectedIndex;
        if (current!=0 && (!automaticFilter || current>2)) return current;
        bool number=Regex.IsMatch(query, "^[0-9]{3,}$");
        if (!number && !query.StartsWith("m_dress_",StringComparison.OrdinalIgnoreCase) &&
            (query.Length<2 || rows.Any(x=>x.Person && x.Matches(query)) ||
             !rows.Any(x=>x.modelOnly && x.Matches(query)))) return 0;
        // Standalone models belong in All and Review, never in wearable outfits.
        return rows.Any(x=>x.Producer && x.Matches(query)) ? 2 : 1;
    }
    void EndBrowse() {
        ownerId = 0;
        if (filter.Items.Count > 5) filter.Items.RemoveAt(5);
    }
    void BrowseOutfits() {
        if (!browse.Enabled || filling) return;
        var item = Selected;
        bool back = ownerId > 0;
        if (!back && (item == null || !wardrobeCounts.ContainsKey(item.character))) return;
        filling = true;
        try {
            if (back) {
                filter.SelectedIndex = returnGroup;
                EndBrowse();
                search.Text = returnSearch;
            } else {
                returnTop = list.TopIndex;
                returnGroup = filter.SelectedIndex;
                returnSearch = search.Text;
                returnItem = item;
                ownerId = item.character;
                filter.Items.Add(item.Name);
                filter.SelectedIndex = 5;
                search.Clear();
            }
        } finally { filling = false; }
        FilterRows(back ? returnItem : item);
        if (back && returnTop >= 0 && returnTop < list.Items.Count) list.TopIndex = returnTop;
        list.Focus();
    }
    void FilterRows(Look select = null) {
        var previous = select ?? Selected;
        int top = list.TopIndex;
        filling = true;
        int found = -1;
        string q = search.Text.Trim();
        list.BeginUpdate();
        try {
            list.Items.Clear();
            int group = filter.SelectedIndex;
            IEnumerable<Look> order = rows;
            if (group == 5) order = rows.Where(x => x.character == ownerId && !x.modelOnly)
                                        .OrderByDescending(x => CanPerform(x));
            foreach (Look x in order) {
                if ((group == 5 && (x.Person || !x.Ready)) ||
                    (group == 4 && (x.Person || !CanPerform(x))) ||
                    (group == 0 && !x.Person) || (group == 1 && (x.Person || !x.Ready)) ||
                    (group == 3 && (x.Person || (CanPerform(x) && !x.retained &&
                         (x.omitted == null || x.omitted.Length==0)) || x.status == "available"))) continue;
                if (!x.Matches(q)) continue;
                int i = list.Items.Add(x);
                if (previous != null && previous.module == x.module && x.Person == previous.Person) found = i;
            }
            if (list.Items.Count > 0) list.SelectedIndex = Math.Max(found, 0);
            if (found >= 0 && top >= 0 && found >= top && found < top + Math.Max(1,list.Height/list.ItemHeight))
                list.TopIndex = top;
        } finally { list.EndUpdate(); filling = false; }
        count.Text = list.Items.Count>0 ? "共 " + list.Items.Count.ToString("N0") + " 项" :
            q.Length>0 && rows.Any(x=>x.Producer && x.Matches(q)) ? "制作人模型可在「待检查」中查看" : "未找到匹配项，试试服装编号";
        SelectItem();
    }
    string Art(Look item, bool face) {
        if (item == null || !item.Ready) return null;
        return Path.Combine(desktop, "External", "Previews", item.card.id + (face ? "_portrait.png" : "_full.png"));
    }
    static Image ImageAt(string path) {
        if (String.IsNullOrEmpty(path) || !File.Exists(path)) return null;
        try {
            using (var file = File.Open(path,FileMode.Open,FileAccess.Read,FileShare.Read|FileShare.Delete))
            using (var image = Image.FromStream(file))
                return new Bitmap(image);
        } catch (Exception) { return null; }
    }
    void ClearIcons() {
        foreach (var entry in icons.Values) entry.Picture.Dispose();
        icons.Clear();
    }
    Image RowImage(string file, string source) {
        if (file==null) return null;
        try {
            var info=new FileInfo(file);
            if (!info.Exists) return null;
            string stamp=info.LastWriteTimeUtc.Ticks+"-"+info.Length;
            CachedIcon cached;
            if (icons.TryGetValue(file,out cached)) {
                if (cached.Stamp==stamp && cached.Source==source) return cached.Picture;
                cached.Picture.Dispose();
                icons.Remove(file);
            }
            if (source!=null) {
                var marker=new FileInfo(file+".rev");
                // Older static-only installations have unmarked previews.
                // An old PNG is never proof of a newer LIVE revision.
                if (!marker.Exists) {
                    if (!source.StartsWith("static\n",StringComparison.Ordinal)) return null;
                } else {
                    if (marker.Length>1024 || (marker.Attributes & FileAttributes.ReparsePoint)!=0) return null;
                    string revision=ReadText(marker.FullName);
                    if (!revision.StartsWith(source,StringComparison.Ordinal) ||
                        !revision.EndsWith("\n"+stamp,StringComparison.Ordinal)) return null;
                }
            }
            var image=ImageAt(file);
            if (image==null) return null;
            if (icons.Count>90) ClearIcons();
            icons.Add(file,new CachedIcon{ Picture=image,Stamp=stamp,Source=source });
            return image;
        } catch(IOException) {} catch(UnauthorizedAccessException) {}
        return null;
    }
    void UpdateSelectionCaption() {
        Look x = Selected;
        bool ready = x != null && x.Ready;
        int countForActor = 0;
        if (x != null && !x.modelOnly) wardrobeCounts.TryGetValue(x.character, out countForActor);
        browse.Enabled = ownerId > 0 || (ready && countForActor > 0);
        browse.Text = ownerId > 0 ? (returnGroup == 0 ? "返回人物" : "返回列表") :
            countForActor > 0 ? "她的服装  ·  " + countForActor : "她的服装";
        browse.AccessibleName = browse.Text;
        UpdateActions();
        name.Text = x == null ? (rows.Count == 0 ? "等待首次同步" : "没有匹配的项目") :
            x.Name + (x.Person ? "" : "   /   " + x.Title);
        string code = x == null ? "" : (x.module ?? "").Replace("m_dress_", "").ToUpperInvariant();
        if (!ready) subtitle.Text = x == null ? "可按人物、服装名或编号搜索" : code + "   ·   " + State(x);
        else {
            string tags = "衣服" + (x.card.face ? "   脸部" : "") + (x.card.hair ? "   发型" : "") +
                (x.card.slots != 0 ? "   配饰" : "");
            int variants = x.aliases == null ? 0 : x.aliases.Length;
            var current = SourceLook(x);
            string note = current != null && current.retained ? "使用上次完整造型" :
                !CanPerform(current) ? x.Person && concertCounts.ContainsKey(x.character) ?
                "默认服装仅供预览，可从「她的服装」选择" : "仅供预览" : "";
            subtitle.Text = (x.FittingNote.Length==0 ? "" : x.FittingNote+"   ·   ") +
                (note.Length == 0 ? "" : note + "   ·   ") +
                tags + (variants > 1 ? "   ·   " + variants + " 个共用套装" : "") +
                (x.omitted != null && x.omitted.Length > 0 ? "   ·   配饰不全" : "") + "      " + code;
        }
    }
    void SelectItem() {
        UpdateSelectionCaption();
        Look x = Selected;
        bool ready = x != null && x.Ready;
        preview.UpdateImage(ImageAt(Art(x, true)), x == null ? "" : State(x));
        if (viewport != null) {
            try {
                selectModel.Invoke(viewport, new object[] { ready ? x.card.id : null, ready ? x.character : 0, ready && !x.Person });
            } catch (Exception ex) {
                viewport.Visible=false;
                viewError=status.Text="预览未载入    "+ex.GetBaseException().Message;
            }
        }
    }
    static string State(Look item) {
        switch (item.status) {
            case "missing": return "缺少 " + (item.missing == null ? 0 : item.missing.Length) + " 个文件";
            case "error": return "模型检查未通过";
            case "incompatible": return item.Producer ? "制作人使用独立骨架，无法换装" : item.reason ?? "骨架不匹配";
            case "available": return "等待转换";
            default: return item.Ready ? "可用" : "缺少模型";
        }
    }
    void DrawRow(object sender, DrawItemEventArgs e) {
        if (e.Index < 0 || e.Index >= list.Items.Count) return;
        var x = (Look)list.Items[e.Index];
        bool selected = (e.State & DrawItemState.Selected) != 0;
        var g = e.Graphics;
        Color bg = selected ? UI.Blend(surface, UI.Accent, UI.IsDark ? .20f : .11f) : surface;
        using (var paint = new SolidBrush(bg)) g.FillRectangle(paint, e.Bounds);
        if (selected) using (var bar = new SolidBrush(UI.Accent))
            g.FillRectangle(bar, e.Bounds.X, e.Bounds.Y + size(8), size(4), e.Bounds.Height - size(16));
        var area = new Rectangle(size(12), e.Bounds.Top + size(7), size(48), size(48));
        using (var path = UI.Round(area, size(9))) {
            using (var brush = new SolidBrush(UI.Blend(bg, UI.Dim, .13f))) g.FillPath(brush, path);
            if (x.Ready) {
                string live;
                string source=!x.Person && liveIds.TryGetValue(x.card.id,out live) ? live : "static";
                var picture=RowImage(Path.Combine(statePath,"Thumbnails-v2",x.card.id+".png"),
                    source+"\n"+x.card.id+"|"+x.character+"|");
                bool posed=picture!=null;
                if (!posed) picture=RowImage(Art(x,true),null);
                if (picture != null) {
                    var state = g.Save();
                    g.SetClip(path);
                    g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                    float width = posed ? picture.Width : Math.Min(picture.Width, picture.Height*.58f);
                    g.DrawImage(picture, area, (picture.Width-width)/2f, 0, width, width, GraphicsUnit.Pixel);
                    g.Restore(state);
                }
            }
        }
        var box = new Rectangle(size(71), e.Bounds.Top + size(8), e.Bounds.Width - size(82), size(23));
        var style = TextFormatFlags.EndEllipsis | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix;
        TextRenderer.DrawText(g, x.Person ? x.Name : x.Title, strong, box, UI.Text, style);
        box.Offset(0, size(22));
        int available, perform;
        concertCounts.TryGetValue(x.character, out perform);
        string label = x.Ready ? x.Person ?
            (wardrobeCounts.TryGetValue(x.character, out available) ? available + " 套服装    ·    " +
             perform + " 套可演出" : "SCSP    /    " + x.character.ToString("00")) :
            (x.retained ? "已保留  " : !CanPerform(x) ? "预览  " : x.unlisted && !x.modelOnly ? "试穿  " : "") +
            x.Name + "    /    " + (x.modelOnly ? x.FittingNote : (x.module ?? "").Replace("m_dress_", "").ToUpperInvariant()) : State(x);
        TextRenderer.DrawText(g, label, small, box, x.Ready ? UI.Dim : UI.Bad, style);
    }
    static bool Verified(string file, string expected) {
        if (!File.Exists(file)) return false;
        using (var sha = SHA256.Create())
        using (var input = File.OpenRead(file))
            return String.Equals(BitConverter.ToString(sha.ComputeHash(input)).Replace("-", ""), expected,
                StringComparison.OrdinalIgnoreCase);
    }
    static string Q(string path) {
        if (path.IndexOf('"') >= 0 || path.IndexOf('\n') >= 0) throw new InvalidDataException("路径无效");
        return "\"" + path + (path.EndsWith("\\") ? "\\" : "") + "\"";
    }
    void SelectFolder() {
        using (var dialog = new FolderBrowserDialog { Description = "选择 SCSP 的 imasscprism 或 D 文件夹", ShowNewFolderButton = false }) {
            string initial = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "AppData", "LocalLow", "BNE", "imasscprism");
            if (Directory.Exists(initial)) dialog.SelectedPath = initial;
            if (dialog.ShowDialog(this) == DialogResult.OK) BeginSync(dialog.SelectedPath);
        }
    }
    void BeginSync(string path) {
        if (!autoSync || (worker != null && !worker.HasExited)) return;
        feedback = "";
        string python = Path.Combine(desktop, "runtime", "python.exe");
        string script = Path.Combine(root, "wardrobe", "actors_sync.py");
        try {
            if (!Verified(python, PythonHash) || !File.Exists(script)) {
                feedback = status.Text = "未找到匹配的 GakuActors 1.1.0 工具，请检查本地安装";
                return;
            }
            if (worker != null) worker.Dispose();
            worker = Process.Start(new ProcessStartInfo(python, "-I -B -X utf8 " + Q(script) + " " + Q(desktop) +
                (path == null ? "" : " --cache " + Q(path))) {
                WorkingDirectory = desktop, UseShellExecute = false, CreateNoWindow = true,
                WindowStyle = ProcessWindowStyle.Hidden
            });
            feedback = "";
            status.Text = "正在检查本地缓存…";
            scan.Enabled = false;
        } catch (Exception e) { feedback = status.Text = "同步未启动  " + e.Message; }
    }
    void UpdateProgress() {
        try {
            string indexPath = Path.Combine(desktop, "local-wardrobe.json");
            if (File.Exists(indexPath) && File.GetLastWriteTimeUtc(indexPath) != lastRead) ReadModels();
            string path = Path.Combine(statePath, "progress.json");
            bool busy = worker != null && !worker.HasExited;
            if (File.Exists(path)) {
                var p = json.Deserialize<Progress>(ReadText(path));
                string line;
                switch (p.state) {
                    case "start": line = "正在定位 SCSP 目录…"; break;
                    case "scan": line = "检查新增文件   " + p.done.ToString("N0") + " / " + p.total.ToString("N0"); break;
                    case "index": line = "正在校验人物与服装索引…"; break;
                    case "bind": line = "检查模型绑定   " + p.done.ToString("N0") + " / " + p.total.ToString("N0"); break;
                    case "convert": line = "本次转换   " + p.done + " / " + p.total + "    可关闭此窗口"; break;
                    case "live": line = "正在检查新造型的 LIVE 效果   " + p.done + " / " + p.total + "    可关闭此窗口"; break;
                    case "partial": line = (String.IsNullOrEmpty(p.message) ? "部分造型缺件，已保留旧版" : p.message)
                                           + "    详见「待检查」"; break;
                    case "error": line = "同步中断   " + p.message; break;
                    default: line = viewError.Length>0 ? viewError : Guide; break;
                }
                if (worker != null && worker.HasExited && worker.ExitCode == 3 &&
                    !new[] { "done", "partial", "error" }.Contains(p.state)) {
                    try { using (var other = Process.GetProcessById(p.pid)) busy = !other.HasExited; }
                    catch (ArgumentException) { busy = false; }
                }
                status.Text = String.IsNullOrEmpty(feedback) ? line : feedback;
            } else if (!busy && worker != null) status.Text = "未能读取同步状态，请检查本地目录";
            scan.Enabled = !busy;
        } catch (IOException) { }
        catch (Exception e) { status.Text = "同步状态读取失败  " + e.Message; }
    }

    void SaveLook() {
        var x = Selected;
        var b = target.SelectedItem as Base;
        if (!save.Enabled || x == null || b == null || !x.Ready) return;
        try {
            var source = SourceLook(x) ?? x;
            string id = source.card.id;
            if (!File.Exists(Path.Combine(desktop, "External", id + ".json")))
                throw new InvalidDataException("人物卡已移走，请重新同步");
            int part = parts.SelectedIndex;
            string label = b.Label + " · " + x.Name + " · " + (x.Person ? "" : x.Title + " · ") + parts.Text;
            if (label.Length > 48) label = label.Substring(0, 48);
            var look = new Dictionary<string, object> {
                { "base", "native:" + b.Id }, { "card", id },
                { "face_card", part == 0 || part == 2 ? id : "" },
                { "hair_card", part == 0 || part == 3 ? id : "" },
                { "mask", GakuStageClient.PartsMask(part, source.card.slots) }, { "size", 1000 }, { "parts", null },
                { "preset", "catalog-outfit" }, { "head", b.Head }, { "body", b.Body }
            };
            var item = new Dictionary<string, object> { { "name", label }, { "look", look } };
            string file = Path.Combine(desktop, "WardrobeLooks.json");
            string text = File.Exists(file) ? ReadText(file) : null;
            var items = text == null ? new List<Dictionary<string, object>>() :
                json.Deserialize<List<Dictionary<string, object>>>(text);
            if (items == null || items.Any(row => row == null || !row.ContainsKey("name") || !row.ContainsKey("look")))
                throw new InvalidDataException("已有搭配文件格式异常，未覆盖");
            foreach (var old in items) {
                var fields = old["look"] as IDictionary<string, object>;
                if (fields != null && fields.Count == look.Count &&
                    look.All(kv => fields.ContainsKey(kv.Key) && Object.Equals(fields[kv.Key], kv.Value))) {
                    feedback = status.Text = "已保存过这套搭配，可在 GakuActors「我的预设」中查看";
                    return;
                }
            }
            items.Add(item);
            string temp = file + "." + Guid.NewGuid().ToString("N") + ".tmp";
            try {
                File.WriteAllText(temp, json.Serialize(items), new UTF8Encoding(false));
                if (text == null) File.Move(temp, file);
                else {
                    if (ReadText(file) != text) throw new IOException("搭配文件已变化，请再保存一次");
                    File.Replace(temp, file, file + "." + DateTime.Now.ToString("yyyyMMdd-HHmmss-fff") + ".bak");
                }
            } finally { if (File.Exists(temp)) File.Delete(temp); }
            feedback = status.Text = "已保存。可从「更多」打开高级导播台，在「我的预设」中载入。";
        } catch (Exception e) {
            feedback = status.Text = "保存失败    " + e.Message;
        }
    }
    void OpenDesktop() {
        string app = Path.Combine(desktop, "GakuActors.Desktop.exe");
        try {
            if (!Verified(app, AppHash)) throw new InvalidDataException("未找到匹配的 GakuActors 1.1.0 桌面端");
            var process = Process.Start(new ProcessStartInfo(app) { WorkingDirectory = desktop, UseShellExecute = false });
            if (process != null) process.Dispose();
        } catch (Exception e) { feedback = status.Text = "无法打开    " + e.Message; }
    }
    protected override void Dispose(bool disposing) {
        if (disposing) {
            refresh.Dispose();
            frames.Dispose();
            stageTimer.Dispose();
            if (worker != null) worker.Dispose();
            ClearIcons();
            foreach (Font f in fonts) f.Dispose();
        }
        base.Dispose(disposing);
    }

    sealed class Stage : Panel {
        readonly float scale;
        public bool CloseUp;
        Image art;
        string note;
        public Stage(float scale) {
            this.scale = scale;
            DoubleBuffered = true;
            ResizeRedraw = true;
            AccessibleName = "3D 试衣间";
        }
        public void UpdateImage(Image next, string text) {
            if (art != null) art.Dispose();
            art = next;
            note = text;
            Invalidate();
        }
        protected override void Dispose(bool disposing) {
            if (disposing && art != null) { art.Dispose(); art = null; }
            base.Dispose(disposing);
        }
        protected override void OnPaint(PaintEventArgs e) {
            base.OnPaint(e);
            var g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            float w = ClientSize.Width, h = ClientSize.Height;
            if (w < 8 || h < 8) return;
            using (var tint = new SolidBrush(UI.Blend(BackColor, UI.Accent, .09f)))
                g.FillEllipse(tint, w * .5f - h * .38f, h * .115f, h * .76f, h * .76f);
            using (var stroke = new Pen(UI.Blend(BackColor, UI.Dim, .18f), Math.Max(1, scale))) {
                g.DrawEllipse(stroke, w * .5f - h * .42f, h * .075f, h * .84f, h * .84f);
                g.DrawLine(stroke, w * .12f, h * .925f, w * .88f, h * .925f);
            }
            using (var pen = new Pen(UI.Accent, 5 * scale))
                g.DrawLine(pen, 16 * scale, 31 * scale, 59 * scale, 20.3f * scale);
            using (var font = new Font(UI.UprightLatin, 12 * scale, FontStyle.Bold, GraphicsUnit.Pixel)) {
                TextRenderer.DrawText(g, "SCSP", font, new Point((int)(15 * scale), (int)(37 * scale)), UI.Text);
                string view = CloseUp ? "PORTRAIT" : "FULL VIEW";
                TextRenderer.DrawText(g, view, font, new Rectangle(0, (int)(15 * scale), (int)(w - 15 * scale), (int)(20 * scale)),
                    UI.Dim, TextFormatFlags.Right | TextFormatFlags.VerticalCenter);
            }
            if (art != null) {
                float side=Math.Min(w,h)*.60f;
                float crop=Math.Min(art.Width,art.Height*.58f);
                g.InterpolationMode=InterpolationMode.HighQualityBicubic;
                var bounds=new RectangleF((w-side)/2,(h-side)/2,side,side);
                using (var circle=new GraphicsPath()) {
                    circle.AddEllipse(bounds);
                    var prior=g.Save();
                    g.SetClip(circle);
                    g.DrawImage(art, bounds,new RectangleF((art.Width-crop)/2f,0,crop,crop),GraphicsUnit.Pixel);
                    g.Restore(prior);
                }
            } else {
                TextRenderer.DrawText(g, String.IsNullOrEmpty(note) ? "暂无预览" : note, Font, ClientRectangle,
                    UI.Dim, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
            }
        }
    }
}
