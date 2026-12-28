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

// File resolution and the thumbnail cache are independent of WebView2.
// A static wardrobe id can acquire, change or lose its LIVE export.
sealed class PreviewFiles {
    static readonly Regex Rig = new Regex(@"\Arig_[a-zA-Z0-9_-]{1,60}\z");
    readonly string desktop, cards, models;
    readonly JavaScriptSerializer serializer = new JavaScriptSerializer { MaxJsonLength = 128*1024 };
    readonly Dictionary<int,string> actors = new Dictionary<int,string>();
    Dictionary<string,string> live;
    Dictionary<string,Look> outfits;
    string liveWrite, wardrobeWrite;

    public PreviewFiles(string folder) {
        desktop = Path.GetFullPath(folder).TrimEnd(Path.DirectorySeparatorChar);
        cards = Path.Combine(desktop, "External");
        models = Path.Combine(desktop, "ExternalModels");
        // Use the registered character map so different revisions of
        // a GLB can coexist without taking the first directory on disk.
        string roster = Path.Combine(desktop, "local-scsp.json");
        if (File.Exists(roster)) {
            var catalog = serializer.Deserialize<LocalIndex>(ReadText(roster));
            foreach (var item in catalog.cards ?? new Entry[0]) {
                if (item.character > 0 && Rig.IsMatch(item.id ?? "")) actors[item.character] = item.id;
            }
        }
    }
    sealed class Entry {
        public string id { get;set; }
        public int character { get;set; }
        public string source { get;set; }
        public string[] accessories { get;set; }
    }
    sealed class LocalIndex { public Entry[] cards { get;set; } }
    sealed class Wardrobe { public Look[] outfits { get;set; } }
    sealed class Look {
        public Entry card { get;set; }
        public string status { get;set; }
        public int character { get;set; }
        public string module { get;set; }
        public string[] modules { get;set; }
    }
    sealed class LiveIndex { public Dictionary<string,string> mapping { get;set; } }
    sealed class Surface { public string recipe { get;set; } }
    sealed class Lighting { public Surface stage { get;set; } }
    sealed class LiveCard {
        public string game { get;set; }
        public string localModule { get;set; }
        public string localOriginal { get;set; }
        public string[] localModules { get;set; }
        public string source { get;set; }
        public Lighting localLighting { get;set; }
    }
    internal static string AllowedFile(string folder, string name, long limit) {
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
        string value = Path.GetFullPath(serializer.Deserialize<Entry>(ReadText(cfg)).source);
        string dir = Path.GetDirectoryName(value);
        if (!String.Equals(Path.GetDirectoryName(dir),models,StringComparison.OrdinalIgnoreCase) ||
            (new DirectoryInfo(models).Attributes & FileAttributes.ReparsePoint) != 0 ||
            !Regex.IsMatch(Path.GetFileName(dir),dress ? @"\Awardrobe_[0-9a-f]{16}(_base)?\z" :
                @"\Ascsp_[0-9]{2,4}_[0-9a-f]{10}_[0-9a-f]{10}\z") ||
            !Regex.IsMatch(Path.GetFileName(value),dress ? @"\ASCSP\.fbx\z" : @"\Aidol_[0-9]{2,4}\.fbx\z"))
            throw new InvalidDataException("不支持的本地模型");
        return AllowedFile(dir,dress ? "SCSP.fbx" : Path.GetFileNameWithoutExtension(value)+".glb",128*1024*1024);
    }
    static string Stamp(string path) {
        var f=new FileInfo(path);
        return f.LastWriteTimeUtc.Ticks+"-"+f.Length;
    }
    static string ReadText(string file) {
        // The synchronizer publishes by replacement, including while a
        // preview is open. Never hold a lock that blocks that replacement.
        using (var stream=File.Open(file,FileMode.Open,FileAccess.Read,FileShare.Read|FileShare.Delete))
        using (var reader=new StreamReader(stream)) return reader.ReadToEnd();
    }
    bool MatchesOutfit(string id, int character, LiveCard entry) {
        string file=AllowedFile(desktop,"local-wardrobe.json",32*1024*1024);
        string stamp=Stamp(file);
        if (outfits==null || stamp!=wardrobeWrite) {
            var reader=new JavaScriptSerializer { MaxJsonLength=32*1024*1024 };
            var wardrobe=reader.Deserialize<Wardrobe>(ReadText(file));
            var next=new Dictionary<string,Look>();
            if (wardrobe!=null) foreach(var row in wardrobe.outfits ?? new Look[0]) {
                if (row==null || row.status!="ready" || row.card==null || row.card.id==null) continue;
                // An ambiguous static id cannot establish a unique outfit.
                next[row.card.id]=next.ContainsKey(row.card.id) ? null : row;
            }
            outfits=next;
            wardrobeWrite=stamp;
        }
        Look look;
        if (!outfits.TryGetValue(id,out look) || look==null || look.character!=character ||
            look.modules==null || look.modules.Length!=3 || String.IsNullOrEmpty(look.module) ||
            look.module!=entry.localModule || look.module!=look.modules[2]) return false;
        var extras=look.card.accessories ?? new string[0];
        if (entry.localModules.Length!=3+extras.Length) return false;
        for(int i=0;i<entry.localModules.Length;i++) {
            string module=i<3 ? look.modules[i] : extras[i-3];
            if (String.IsNullOrEmpty(module) || entry.localModules[i]!=module) return false;
        }
        return true;
    }
    // The direct LIVE export also owns the moving makeup, selected clothing
    // variants and repaired attachment geometry. Use exactly that mesh when
    // its index points back at the requested preview. Never serve an arbitrary
    // external path provided by a card, and keep static-only installs working.
    string PerformanceSource(string id, int character) {
        string root=Path.Combine(Path.GetDirectoryName(desktop),"LiveLibrary");
        if (!Directory.Exists(root) || (new DirectoryInfo(root).Attributes & FileAttributes.ReparsePoint)!=0)
            return null;
        string index=AllowedFile(root,"live-cards.json",16*1024*1024);
        string stamp=Stamp(index);
        if (live==null || stamp!=liveWrite) {
            var reader=new JavaScriptSerializer { MaxJsonLength=16*1024*1024 };
            var current=reader.Deserialize<LiveIndex>(ReadText(index));
            live=current==null ? null : current.mapping;
            liveWrite=stamp;
        }
        string key;
        if (live==null || !live.TryGetValue(id,out key) || !Regex.IsMatch(key ?? "",@"\Arig_[a-f0-9]{16}\z"))
            return null;
        string card=AllowedFile(Path.Combine(root,"External"),key+".json",128*1024);
        var entry=serializer.Deserialize<LiveCard>(ReadText(card));
        if (entry==null || entry.localOriginal!=id || entry.game!="SCSP" || entry.localModules==null ||
            entry.localModules.Length<3 || entry.localModules[0]!="m_head_"+character.ToString("00") ||
            entry.localLighting==null || entry.localLighting.stage==null ||
            entry.localLighting.stage.recipe!="stage-surfaces-4" || !MatchesOutfit(id,character,entry)) return null;
        string parent=Path.Combine(root,"ExternalModels");
        if ((new DirectoryInfo(parent).Attributes & FileAttributes.ReparsePoint)!=0) return null;
        string path=AllowedFile(Path.Combine(parent,key.Substring(4)),"SCSP.fbx",128*1024*1024);
        return String.Equals(path,entry.source,StringComparison.OrdinalIgnoreCase) ? path : null;
    }
    string OutfitSource(string id, int character) {
        string preview=Source(id,true);
        try { return PerformanceSource(id,character) ?? preview; }
        catch(IOException) {} catch(UnauthorizedAccessException) {}
        catch(ArgumentException) {} catch(InvalidOperationException) {} catch(FormatException) {}
        return preview;
    }
    public Model Resolve(string id, int character, bool outfit) {
        string rig=id;
        // Guest heads may have an outfit without a standalone GLB.
        // dress() hides this rig and uses only its pose. All visible parts
        // still come from the requested outfit, including the face and hair.
        if (outfit && !actors.TryGetValue(character,out rig) && !actors.TryGetValue(1,out rig))
            throw new InvalidDataException("缺少可用的 SCSP 站姿");
        string actor=Source(rig,false);
        string garment=outfit ? OutfitSource(id,character) : null;
        string icon=Path.Combine(Path.GetDirectoryName(desktop),"ScspIndex","Thumbnails-v2",id+".png");
        return new Model(id,character,actor,garment,icon);
    }

    public sealed class Model {
        public readonly string Id, Actor, Garment, Icon, Revision, LiveId;
        public readonly int Character;
        public Model(string id, int character, string actor, string garment, string icon) {
            Id=id; Character=character; Actor=actor; Garment=garment; Icon=icon;
            string folder=garment==null ? "" : Path.GetFileName(Path.GetDirectoryName(garment));
            LiveId=folder.Length==16 ? "rig_"+folder : null;
            Revision=(LiveId ?? "static")+"\n"+id+"|"+character+"|"+Path.GetFileName(Path.GetDirectoryName(actor))+
                "|"+Stamp(actor)+"|"+folder+"|"+(garment==null ? "" : Stamp(garment));
        }
        public bool HasThumbnail() {
            try {
                string folder=Path.GetDirectoryName(Icon);
                string meta=AllowedFile(folder,Path.GetFileName(Icon)+".rev",1024);
                var png=AllowedFile(folder,Path.GetFileName(Icon),90000);
                return ReadText(meta)==Revision+"\n"+Stamp(png);
            } catch(IOException) {} catch(UnauthorizedAccessException) {}
            return false;
        }
        static string Publish(string file, byte[] bytes) {
            var tmp=Path.Combine(Path.GetDirectoryName(file),Guid.NewGuid().ToString("N")+".tmp");
            try {
                using(var stream=new FileStream(tmp,FileMode.CreateNew,FileAccess.Write)) stream.Write(bytes,0,bytes.Length);
                // A concurrent writer may replace the destination before the
                // metadata is published. Record the stamp of our own file.
                string stamp=Stamp(tmp);
                if (!File.Exists(file)) File.Move(tmp,file);
                else if ((File.GetAttributes(file) & FileAttributes.ReparsePoint)==0) File.Replace(tmp,file,null);
                else throw new IOException("缩略图路径无效");
                return stamp;
            } finally { if(File.Exists(tmp)) File.Delete(tmp); }
        }
        public void KeepThumbnail(string data) {
            const string png="data:image/png;base64,";
            if (String.IsNullOrEmpty(data) || !data.StartsWith(png,StringComparison.Ordinal) || HasThumbnail()) return;
            var raw=Convert.FromBase64String(data.Substring(png.Length));
            if (raw.Length<32 || raw.Length>90000 || BitConverter.ToUInt64(raw,0)!=0x0A1A0A0D474E5089UL ||
                BitConverter.ToUInt32(raw,16)!=0xb0000000 || BitConverter.ToUInt32(raw,20)!=0xb0000000) return;
            var folder=new DirectoryInfo(Path.GetDirectoryName(Icon));
            if ((Directory.CreateDirectory(folder.Parent.FullName).Attributes & FileAttributes.ReparsePoint)!=0 ||
                (Directory.CreateDirectory(folder.FullName).Attributes & FileAttributes.ReparsePoint)!=0) return;
            // Keep the original PNG name for existing launchers. The stamp
            // links the image to its actual source and is published last.
            string stamp=Publish(Icon,raw);
            Publish(Icon+".rev",System.Text.Encoding.UTF8.GetBytes(Revision+"\n"+stamp));
        }
    }
}

// Optional, out-of-tree WebView2 control. All requests, including typos, are
// answered locally. File names originate in checked card metadata, never JS.
public sealed class ScspViewport : Panel {
    const string Origin = "https://scsp-viewer.invalid/";
    static readonly string Home = Path.GetDirectoryName(typeof(ScspViewport).Assembly.Location);
    static readonly Regex ImageName = new Regex(@"\A[a-zA-Z0-9_ .@()+-]{1,168}\.png\z",RegexOptions.IgnoreCase);
    static bool loaderSet;
    readonly WebView2 browser = new WebView2();
    readonly JavaScriptSerializer serializer = new JavaScriptSerializer { MaxJsonLength = 128*1024 };
    readonly Action<string> notify;
    readonly PreviewFiles files;
    readonly Timer debounce = new Timer {Interval = 88};
    readonly Timer refresh = new Timer {Interval = 3200};
    readonly string colors;
    PreviewFiles.Model selected;
    string loadId;
    bool pageReady, failed, dead;
    public string ReadyId { get; private set; }
    public string ReadyLiveId { get { return ReadyId==null ? null : selected.LiveId; } }
    public string Diagnostic { get; private set; }

    public ScspViewport(string folder, string palette, Action<string> report) {
        files=new PreviewFiles(folder);
        colors=palette;
        notify=report;
        Dock=DockStyle.Fill;
        browser.Dock=DockStyle.Fill;
        browser.DefaultBackgroundColor=Color.Transparent;
        Controls.Add(browser);
        debounce.Tick += delegate { debounce.Stop(); SendSelection(); };
        // Older launchers do not select the current outfit again on sync.
        refresh.Tick += delegate { RefreshOutfit(); };
        HandleCreated += delegate { if (!dead && browser.CoreWebView2 == null && !failed) Initialize(); };
    }
    sealed class State { public string @event { get;set; } public string id { get;set; } public string message {get;set;} public string image {get;set;} }
    void Error(string message) {
        if (dead) return;
        debounce.Stop();
        refresh.Stop();
        selected=null;
        loadId=null;
        Diagnostic = message;
        ReadyId = null;
        Visible=false;
        notify("3D 预览暂不可用    " + message);
    }
    public bool HasThumbnail(string id, int character, bool outfit, out string liveId) {
        var model=files.Resolve(id,character,outfit);
        liveId=model.LiveId;
        return model.HasThumbnail();
    }
    void BeginLoad(PreviewFiles.Model next) {
        debounce.Stop();
        refresh.Stop();
        selected=next;
        // The existing stage uses id for URL routing, request de-duplication
        // and all callbacks. An opaque per-load value also separates A/B/A.
        loadId=next==null ? null : Guid.NewGuid().ToString("N");
        ReadyId=null;Diagnostic="";
        Visible=false;
        if (next==null) { SendSelection(); return; }
        if (next.Garment!=null) refresh.Start();
        if (pageReady) debounce.Start();
    }
    public void SelectCard(string id, int character, bool outfit) {
        if (dead || failed) return;
        if (String.IsNullOrEmpty(id)) { BeginLoad(null); return; }
        try {
            var next=files.Resolve(id,character,outfit);
            if (selected!=null && selected.Revision==next.Revision &&
                (ReadyId==null || selected.HasThumbnail())) return;
            BeginLoad(next);
        } catch(Exception ex) { BeginLoad(null); Error(ex.Message); }
    }
    bool RefreshOutfit() {
        if (dead || failed || selected==null) return false;
        if (selected.Garment==null) return true;
        try {
            var next=files.Resolve(selected.Id,selected.Character,true);
            if (next.Revision==selected.Revision) return true;
            BeginLoad(next);
        } catch(Exception ex) { BeginLoad(null); Error(ex.Message); }
        return false;
    }
    void SendSelection() {
        if (dead || failed || !pageReady) return;
        try {
            var data = new {id=loadId,garment=selected!=null && selected.Garment!=null,
                colors=serializer.DeserializeObject(colors), icon=selected!=null && !selected.HasThumbnail()};
            browser.CoreWebView2.PostWebMessageAsJson(serializer.Serialize(data));
        } catch(Exception ex) { Error(ex.Message); }
    }
    void Receive(object sender, CoreWebView2WebMessageReceivedEventArgs e) {
        if (dead || e.Source!=Origin) return;
        try {
            var m=serializer.Deserialize<State>(e.TryGetWebMessageAsString());
            if (m.@event=="loaded") {
                if (!pageReady) { pageReady=true; SendSelection(); }
                return;
            }
            if (m.@event=="error" && !pageReady && m.id==null) { Error(m.message); return; }
            // A manifest can change while the page is loading the old mesh.
            if (m.id==null || m.id!=loadId || !RefreshOutfit()) return;
            if (m.@event=="icon") {
                try { selected.KeepThumbnail(m.image); } catch (IOException) {} catch (UnauthorizedAccessException) {} catch (FormatException) {}
            }
            else if (m.@event=="ready") {
                ReadyId=selected.Id;
                Visible=true;
                BringToFront();
                notify("");
            } else if (m.@event=="error") Error(m.message);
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
                    path=PreviewFiles.AllowedFile(Home,"index.html",64*1024);
                    type="text/html; charset=utf-8";
                } else if (resource=="stage.js") {
                    path=PreviewFiles.AllowedFile(Home,"stage.js",4*1024*1024);
                    type="text/javascript; charset=utf-8";
                } else if (selected!=null && resource.StartsWith("model/"+loadId+"/",StringComparison.Ordinal)) {
                    string key=Uri.UnescapeDataString(resource.Substring(7+loadId.Length));
                    if (key=="actor.glb") path=selected.Actor;
                    else if (key=="garment.fbx") path=selected.Garment;
                    else if (selected.Garment!=null && ImageName.IsMatch(key)) {
                        path=PreviewFiles.AllowedFile(Path.GetDirectoryName(selected.Garment),key,32*1024*1024);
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
            refresh.Dispose();
            browser.Dispose();
        }
        base.Dispose(disposing);
    }
}
