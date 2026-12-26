using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

// Optional, out-of-tree WebView2 control. All requests, including typos, are
// answered locally. File names originate in checked card metadata, never JS.
public sealed class ScspViewport : Panel {
    const string Origin = "https://scsp-viewer.invalid/";
    static readonly string Home = Path.GetDirectoryName(typeof(ScspViewport).Assembly.Location);
    static readonly Regex Rig = new Regex(@"\Arig_[a-zA-Z0-9_-]{1,60}\z");
    static readonly Regex ImageName = new Regex(@"\A[a-zA-Z0-9_ .@()+-]{1,168}\.png\z",RegexOptions.IgnoreCase);
    static bool loaderSet;
    readonly string desktop, cards, models;
    readonly WebView2 browser = new WebView2();
    readonly JavaScriptSerializer serializer = new JavaScriptSerializer { MaxJsonLength = 128*1024 };
    readonly Action<string> notify;
    readonly Dictionary<int,string> actors = new Dictionary<int,string>();
    readonly Timer debounce = new Timer {Interval = 88};
    string actor, garment, selected, colors;
    bool pageReady, failed, dead;
    public string ReadyId { get; private set; }
    public string Diagnostic { get; private set; }

    public ScspViewport(string folder, string palette, Action<string> report) {
        desktop = Path.GetFullPath(folder);
        cards = Path.Combine(desktop, "External");
        models = Path.Combine(desktop, "ExternalModels");
        colors = palette;
        notify = report;
        Dock = DockStyle.Fill;
        // Use the registered character map so different revisions of
        // a GLB can coexist without taking the first directory on disk.
        string roster = Path.Combine(desktop, "local-scsp.json");
        if (File.Exists(roster)) {
            var catalog = serializer.Deserialize<LocalIndex>(File.ReadAllText(roster));
            foreach (var item in catalog.cards ?? new Entry[0]) {
                if (item.character > 0 && Rig.IsMatch(item.id ?? "")) actors[item.character] = item.id;
            }
        }
        browser.Dock=DockStyle.Fill;
        browser.DefaultBackgroundColor=Color.Transparent;
        Controls.Add(browser);
        debounce.Tick += delegate { debounce.Stop(); SendSelection(); };
        HandleCreated += delegate { if (!dead && browser.CoreWebView2 == null && !failed) Initialize(); };
    }
    sealed class Entry { public string id { get;set; } public int character { get;set; } public string source { get;set; } }
    sealed class LocalIndex { public Entry[] cards { get;set; } }
    sealed class State { public string @event { get;set; } public string id { get;set; } public string message {get;set;} public string image {get;set;} }
    string Thumbnail(string key) {
        return Path.Combine(Path.GetDirectoryName(desktop),"ScspIndex","Thumbnails-v2",key+".png");
    }
    void KeepThumbnail(string data) {
        const string png="data:image/png;base64,";
        if (String.IsNullOrEmpty(data) || !data.StartsWith(png,StringComparison.Ordinal)) return;
        var raw=Convert.FromBase64String(data.Substring(png.Length));
        if (raw.Length<32 || raw.Length>90000 || BitConverter.ToUInt64(raw,0)!=0x0A1A0A0D474E5089UL ||
            BitConverter.ToUInt32(raw,16)!=0xb0000000 || BitConverter.ToUInt32(raw,20)!=0xb0000000) return;
        var file=Thumbnail(selected);
        if (File.Exists(file)) return;
        var folder=Directory.CreateDirectory(Path.GetDirectoryName(file));
        if ((folder.Attributes & FileAttributes.ReparsePoint)!=0) return;
        var tmp=file+"."+Guid.NewGuid().ToString("N")+".tmp";
        try {
            using(var stream=new FileStream(tmp,FileMode.CreateNew,FileAccess.Write))stream.Write(raw,0,raw.Length);
            File.Move(tmp,file);
        } finally { if(File.Exists(tmp)) File.Delete(tmp); }
    }

    static string AllowedFile(string folder, string name, long limit) {
        if (name != Path.GetFileName(name) || String.IsNullOrWhiteSpace(name) || name.Contains("..") ||
            name.IndexOf(':') != -1) throw new InvalidDataException("文件名无效");
        var f = new FileInfo(Path.Combine(folder,name));
        if (!f.Exists || f.Length < 1 || f.Length > limit || (f.Attributes & FileAttributes.ReparsePoint) != 0
            || (f.Directory.Attributes & FileAttributes.ReparsePoint) != 0)
            throw new FileNotFoundException("本地模型文件缺失");
        return f.FullName;
    }
    string Source(string id, bool dress) {
        if (!Rig.IsMatch(id ?? "")) throw new InvalidDataException("人物编号无效");
        string cfg = AllowedFile(cards, id + ".json", 120*1024);
        string value = Path.GetFullPath(serializer.Deserialize<Entry>(File.ReadAllText(cfg)).source);
        string dir = Path.GetDirectoryName(value);
        if (!String.Equals(Path.GetDirectoryName(dir),models,StringComparison.OrdinalIgnoreCase) ||
            (new DirectoryInfo(models).Attributes & FileAttributes.ReparsePoint) != 0 ||
            !Regex.IsMatch(Path.GetFileName(dir),dress ? @"\Awardrobe_[0-9a-f]{16}(_base)?\z" :
                @"\Ascsp_[0-9]{2,4}_[0-9a-f]{10}_[0-9a-f]{10}\z") ||
            !Regex.IsMatch(Path.GetFileName(value),dress ? @"\ASCSP\.fbx\z" : @"\Aidol_[0-9]{2,4}\.fbx\z"))
            throw new InvalidDataException("不支持的本地模型");
        return AllowedFile(dir,dress ? "SCSP.fbx" : Path.GetFileNameWithoutExtension(value)+".glb",128*1024*1024);
    }
    void Error(string message) {
        if (dead) return;
        Diagnostic = message;
        ReadyId = null;
        Visible=false;
        notify("3D 预览暂不可用    " + message);
    }
    public void SelectCard(string id, int character, bool outfit) {
        debounce.Stop();
        if (dead || failed) return;
        if (id==selected && Visible && ReadyId==id) return;
        selected=null; actor=garment=null; ReadyId=null;Diagnostic="";
        Visible=false;
        if (String.IsNullOrEmpty(id)) { SendSelection();return; }
        try {
            string rig=id;
            if (outfit && !actors.TryGetValue(character, out rig))
                throw new InvalidDataException("缺少对应的 SCSP 站姿");
            actor=Source(rig,false);
            garment=outfit ? Source(id,true) : null;
            selected=id;
            // Keep the current native portrait visible until initialization.
            if (pageReady) debounce.Start();
        } catch(Exception ex) { SendSelection(); Error(ex.Message); }
    }
    void SendSelection() {
        if (dead || failed || !pageReady) return;
        try {
            var data = new {id=selected,garment=garment!=null,colors=serializer.DeserializeObject(colors),
                icon=selected!=null && !File.Exists(Thumbnail(selected))};
            browser.CoreWebView2.PostWebMessageAsJson(serializer.Serialize(data));
        } catch(Exception ex) { Error(ex.Message); }
    }
    void Receive(object sender, CoreWebView2WebMessageReceivedEventArgs e) {
        if (dead || e.Source!=Origin) return;
        try {
            var m=serializer.Deserialize<State>(e.TryGetWebMessageAsString());
            if (m.@event=="loaded") { pageReady=true;SendSelection(); }
            else if (m.@event=="icon" && m.id!=null && m.id==selected) {
                try { KeepThumbnail(m.image); } catch (IOException) {} catch (UnauthorizedAccessException) {}
            }
            else if (m.@event=="ready" && m.id!=null && m.id==selected) {
                ReadyId=m.id;
                Visible=true;
                BringToFront();
                notify("");
            } else if (m.@event=="error" && (m.id==null || m.id==selected)) Error(m.message);
        } catch(Exception ex) { Error(ex.Message); }
    }
    void Request(object sender, CoreWebView2WebResourceRequestedEventArgs args) {
        var env = browser.CoreWebView2.Environment;
        string uri=args.Request.Uri;
        Stream contents=null;
        string type="application/octet-stream";
        try {
            if (!dead && args.Request.Method=="GET" && uri.StartsWith(Origin,StringComparison.Ordinal)) {
                string resource=uri.Substring(Origin.Length), path=null;
                if (resource=="") {
                    path=AllowedFile(Home,"index.html",64*1024);
                    type="text/html; charset=utf-8";
                } else if (resource=="stage.js") {
                    path=AllowedFile(Home,"stage.js",4*1024*1024);
                    type="text/javascript; charset=utf-8";
                } else if (selected!=null && resource.StartsWith("model/"+selected+"/",StringComparison.Ordinal)) {
                    string key=Uri.UnescapeDataString(resource.Substring(7+selected.Length));
                    if (key=="actor.glb") path=actor;
                    else if (key=="garment.fbx") path=garment;
                    else if (garment!=null && ImageName.IsMatch(key)) {
                        path=AllowedFile(Path.GetDirectoryName(garment),key,32*1024*1024);
                        type="image/png";
                    }
                }
                if (path!=null) contents=File.Open(path,FileMode.Open,FileAccess.Read,FileShare.Read|FileShare.Delete);
            }
        } catch(IOException) {} catch(UnauthorizedAccessException) {} catch(ArgumentException) {}
        args.Response=env.CreateWebResourceResponse(contents,contents==null ? 404:200,
            contents==null ? "Not Found":"OK","Content-Type: "+type+"\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff");
    }
    async void Initialize() {
        try {
            if (!loaderSet) {
                CoreWebView2Environment.SetLoaderDllFolderPath(Path.Combine(Home,Environment.Is64BitProcess ? "x64":"x86"));
                loaderSet=true;
            }
            string profile=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                        "IdolmasterLauncher","WardrobeWebView");
            var env=await CoreWebView2Environment.CreateAsync(null,profile);
            if (dead) return;
            await browser.EnsureCoreWebView2Async(env);
            if (dead) return;
            var core=browser.CoreWebView2;
            core.Settings.AreDevToolsEnabled=false;
            core.Settings.AreDefaultContextMenusEnabled=false;
            core.Settings.AreHostObjectsAllowed=false;
            core.Settings.IsZoomControlEnabled=false;
            core.Settings.AreBrowserAcceleratorKeysEnabled=false;
            core.Settings.IsStatusBarEnabled=false;
            core.Settings.IsPasswordAutosaveEnabled=false;
            core.Settings.IsGeneralAutofillEnabled=false;
            core.IsMuted=true;
            core.NewWindowRequested += delegate(object s,CoreWebView2NewWindowRequestedEventArgs e){e.Handled=true;};
            core.PermissionRequested += delegate(object s,CoreWebView2PermissionRequestedEventArgs e){
                e.State=CoreWebView2PermissionState.Deny;};
            core.DownloadStarting += delegate(object s,CoreWebView2DownloadStartingEventArgs e){e.Cancel=true;};
            core.NavigationStarting += delegate(object s,CoreWebView2NavigationStartingEventArgs e){e.Cancel=e.Uri!=Origin;};
            core.AddWebResourceRequestedFilter("*",CoreWebView2WebResourceContext.All,
                CoreWebView2WebResourceRequestSourceKinds.All);
            core.WebResourceRequested+=Request;
            core.WebMessageReceived+=Receive;
            core.ProcessFailed+=delegate {Error("请重新打开试衣间");};
            core.Navigate(Origin);
        } catch(Exception ex) { failed=true; Error(ex.Message); }
    }
    protected override void Dispose(bool disposing) {
        if (disposing && !dead) {
            dead=true;
            debounce.Dispose();
            browser.Dispose();
        }
        base.Dispose(disposing);
    }
}
