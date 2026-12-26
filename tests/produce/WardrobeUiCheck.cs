// Local, isolated UI regression. The fixture must be temporary and have its
// own copy of the preview cards. No game or external application is launched.
using System;
using System.Drawing;
using System.Drawing.Imaging;
using System.IO;
using System.Reflection;
using System.Windows.Forms;
using System.Web.Script.Serialization;

static class WardrobeUiCheck
{
    const BindingFlags Fields = BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public;
    static T Get<T>(object page, string name) where T : class {
        return (T)page.GetType().GetField(name, Fields).GetValue(page);
    }
    static void Pump(Func<bool> done, int limit) {
        var clock=System.Diagnostics.Stopwatch.StartNew();
        while(!done() && clock.ElapsedMilliseconds<limit) {
            Application.DoEvents();
            System.Threading.Thread.Sleep(15);
        }
    }
    static Bitmap CaptureViewport(Control host) {
        var ready=host.GetType().GetProperty("ReadyId");
        var diagnostic=host.GetType().GetProperty("Diagnostic");
        Pump(()=>ready.GetValue(host,null)!=null || !String.IsNullOrEmpty((string)diagnostic.GetValue(host,null)),20000);
        Require(ready.GetValue(host,null)!=null,"Renderer failed "+diagnostic.GetValue(host,null));
        Pump(()=>false,470);
        var browser=host.Controls[0];
        var core=browser.GetType().GetProperty("CoreWebView2").GetValue(browser,null);
        var capture=core.GetType().GetMethod("CapturePreviewAsync");
        var format=Enum.Parse(capture.GetParameters()[0].ParameterType,"Png");
        using(var stream=new MemoryStream()) {
            var task=(System.Threading.Tasks.Task)capture.Invoke(core,new object[]{format,stream});
            Pump(()=>task.IsCompleted,10000);
            Require(task.Status==System.Threading.Tasks.TaskStatus.RanToCompletion,"Capture timed out");
            stream.Position=0;
            using(var original=new Bitmap(stream)) return new Bitmap(original);
        }
    }
    static void Record(Form form, string file) {
        form.PerformLayout();
        form.Refresh();
        Application.DoEvents();
        using (Bitmap shot = new Bitmap(form.ClientSize.Width, form.ClientSize.Height)) {
            // WebView2 owns an independent compositor. Ask it for its actual
            // pixels rather than the blank HWND returned by WM_PRINT.
            var field=form.GetType().GetField("viewport",Fields);
            var host=field==null ? null : field.GetValue(form) as Control;
            using(var viewport=host==null ? null : CaptureViewport(host)) {
                form.Controls[0].DrawToBitmap(shot, form.ClientRectangle);
                if(viewport!=null) {
                    var position=form.PointToClient(host.PointToScreen(Point.Empty));
                    using(var g=Graphics.FromImage(shot))g.DrawImage(viewport,new Rectangle(position,host.ClientSize));
                }
            }
            shot.Save(file, ImageFormat.Png);
        }
    }
    static void Require(bool valid, string note) {
        if (!valid) throw new InvalidDataException(note);
    }
    [STAThread]
    public static void Main(string[] args) {
        try { Run(args); }
        catch(Exception error) {
            for(Exception x=error; x!=null; x=x.InnerException) {
                Console.Error.WriteLine(x.GetType().Name);
                try { Console.Error.WriteLine(x.Message);Console.Error.WriteLine(x.StackTrace); } catch {}
            }
            Environment.ExitCode=1;
        }
    }
    static void Run(string[] args) {
        Application.SetUnhandledExceptionMode(UnhandledExceptionMode.ThrowException);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        var dll = Assembly.LoadFrom(Path.GetFullPath(args[0]));
        string root = Path.GetFullPath(args[1]);
        string desk = Path.Combine(root, "GakuActors");
        Require(File.Exists(Path.Combine(root, "wardrobe.test")) && !File.Exists(Path.Combine(root, "wardrobe", "gakuactors-path.txt")),
                "Provide a disposable test directory");
        foreach (bool dark in new bool[]{ false, true }) {
            string variant = dark ? "dark" : "light";
            dll.GetType("UI").GetMethod("Theme").Invoke(null, new object[] { dark, false, false, false });
            using (var form = (Form)Activator.CreateInstance(dll.GetType("ScspWardrobeDialog"), new object[] { root, 1f, false, "atbm" })) {
                form.StartPosition = FormStartPosition.Manual;
                form.Location = new Point(-5000, -5000);
                form.Show();
                Application.DoEvents();
                if(File.Exists(Path.Combine(root,"wardrobe","viewer","ScspViewport.dll")))
                    Require(Get<Control>(form,"viewport")!=null,"3D viewer not mounted "+Get<Label>(form,"status").Text);
                var filter = Get<ComboBox>(form, "filter");
                var search = Get<TextBox>(form, "search");
                var list = Get<ListBox>(form, "list");
                var save = Get<Button>(form, "save");
                var parts = Get<ComboBox>(form, "parts");
                Require(list.Items.Count == 29 && save.Enabled, "Missing character cards or targets");
                Record(form, Path.Combine(root, "people-" + variant + ".png"));
                var browse = Get<Button>(form,"browse");
                var first = list.SelectedItem;
                search.Text = first.GetType().GetProperty("Name").GetValue(first,null).ToString();
                string originQuery = search.Text;
                Require(browse.Enabled, "Missing actor drilldown");
                browse.PerformClick();
                Require(filter.SelectedIndex == 5 && list.Items.Count > 0 && search.Text == "", "Scope failed");
                foreach (object item in list.Items)
                    Require((int)item.GetType().GetProperty("character").GetValue(item,null) ==
                        (int)first.GetType().GetProperty("character").GetValue(first,null), "Foreign actor in scope");
                Record(form, Path.Combine(root, "artist-" + variant + ".png"));
                search.Text = "nomatch-838315";
                Require(browse.Enabled && !save.Enabled && list.Items.Count==0, "Cannot return from empty results");
                browse.PerformClick();
                Require(filter.SelectedIndex == 0 && search.Text == originQuery && list.SelectedItem == first,
                    "Previous selection was lost");
                search.Clear();
                list.SelectedIndex = 18;
                list.TopIndex = 16;
                browse.PerformClick();
                browse.PerformClick();
                Require(list.SelectedIndex == 18 && list.TopIndex == 16, "Scroll position was lost");
                browse.PerformClick();
                filter.SelectedIndex = 1;
                Require(filter.Items.Count == 5, "Stale actor filter");
                search.Text = "0442";
                Require(list.Items.Count > 0 && save.Enabled, "Missing outfit 0442");
                Record(form, Path.Combine(root, "wardrobe-" + variant + ".png"));
                search.Text = "";
                Require(list.Items.Count >= 5, "Too few outfits");
                list.SelectedIndex = 0;
                Record(form, Path.Combine(root, "choices-" + variant + ".png"));
                search.Text = "nomatch-838315";
                Require(!save.Enabled && list.Items.Count == 0, "Stale selection");
                filter.SelectedIndex = 4;
                search.Text = "";
                var perform = form.GetType().GetMethod("CanPerform", Fields);
                Require(list.Items.Count > 0 && Get<Label>(form,"total").Text.Contains("套可演出"), "No concert outfits");
                foreach (var current in list.Items)
                    Require((bool)perform.Invoke(form, new object[]{current}), "Preview in concert filter");
                int ready = list.Items.Count;
                filter.SelectedIndex = 1;
                int garments = list.Items.Count;
                filter.SelectedIndex = 3;
                Require(list.Items.Count >= garments - ready && list.Items.Count > 0, "Review filter missed outfits");
                var cardFor = form.GetType().GetMethod("CardFor",Fields);
                bool blocked = false;
                foreach (var current in list.Items) {
                    if ((bool)perform.Invoke(form,new object[]{ current })) continue;
                    if (!(bool)current.GetType().GetProperty("Ready").GetValue(current,null)) continue;
                    var request = new object[]{current, false};
                    Require(cardFor.Invoke(form,request) == null && !(bool)request[1], "Preview-only full actor sent");
                    parts.SelectedIndex = 1;
                    Require(cardFor.Invoke(form,request) != null && !(bool)request[1], "Body-only option blocked");
                    parts.SelectedIndex = 0;
                    blocked = true;
                    break;
                }
                Require(blocked, "Need a preview-only outfit in the test fixture");
                filter.SelectedIndex = 0;
                string looks = Path.Combine(desk, "WardrobeLooks.json");
                if (!dark) {
                    save.PerformClick();
                    Require(File.Exists(looks), "Save did not create a preset");
                    string text = File.ReadAllText(looks);
                    Require(text.Contains("native:atbm") && text.Contains("catalog-outfit"), "Wrong target");
                    save.PerformClick();
                    Require(text == File.ReadAllText(looks), "Duplicate saved");
                    parts.SelectedIndex = 1;
                    save.PerformClick();
                    Require(Directory.GetFiles(desk, "*.bak").Length >= 1 && text != File.ReadAllText(looks), "Backup missing");
                    var items = new JavaScriptSerializer().Deserialize<object[]>(File.ReadAllText(looks));
                    Require(items.Length == 2, "Wrong look count");
                }
                form.Close();
            }
            using (var cast = (Form)Activator.CreateInstance(dll.GetType("LiveCastDialog"), new object[] { root, false, 1f })) {
                cast.StartPosition = FormStartPosition.Manual;
                cast.Location = new Point(-5000, -5000);
                cast.Show();
                Record(cast, Path.Combine(root, "mv-" + variant + ".png"));
                cast.Close();
            }
        }
        Console.WriteLine("PASS: original MV page, two themes, 29 people, concert and review filters, preview guard, garment search, save, duplicate and backup");
    }
}
