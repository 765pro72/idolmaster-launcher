// Exercise our own local WebView2 preview in a disposable, off-screen form.
using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

static class ViewportCheck {
    const string light = @"{""paper"":""#f8f5ed"",""ink"":""#212827"",""sub"":""#696963"",""red"":""#df3c24"",""line"":""#e3ded3"",""hint"":""#fffdf8""}";
    public class Row { public string id {get;set;} public string module {get;set;} public int character {get;set;} public Row card {get;set;} }
    public class Index { public Row[] cards {get;set;} public Row[] outfits {get;set;} }
    static bool Icons(string option) { return option=="--icons" || option=="--live-icons"; }
    internal static async Task Exercise(string[] args, ScspViewport view) {
        var js=new JavaScriptSerializer {MaxJsonLength=32*1024*1024};
        var cards=js.Deserialize<Index>(File.ReadAllText(Path.Combine(args[0],"local-scsp.json"))).cards;
        var looks=js.Deserialize<Index>(File.ReadAllText(Path.Combine(args[0],"local-wardrobe.json"))).outfits;
        var browser=(WebView2)view.Controls[0];
        if (Icons(args[2])) {
            bool requireLive=args[2]=="--live-icons";
            var queue=new List<Row>(cards);
            foreach (var look in looks)if(look.card!=null)queue.Add(look);
            int start=int.Parse(args[3]), count=int.Parse(args[4]);
            if (start<0 || start>=queue.Count || count<1) throw new ArgumentOutOfRangeException("icon interval");
            int stop=start+Math.Min(queue.Count-start,count);
            int errors=0, reused=0, rendered=0, live=0;
            for(int i=start;i<stop;i++) {
                var row=queue[i];
                bool outfit=row.card!=null;
                string id=outfit ? row.card.id : row.id;
                try {
                    // The static id stays the same on a LIVE update. Require
                    // the effective revision even when the PNG already exists.
                    string expected, current;
                    bool cached=view.HasThumbnail(id,row.character,outfit,out expected);
                    if (requireLive && outfit && expected==null)
                        throw new InvalidDataException("No matching LIVE export");
                    if (cached) reused++;
                    else {
                        view.SelectCard(id,row.character,outfit);
                        var due=DateTime.UtcNow.AddSeconds(12);
                        while(view.ReadyId!=id && String.IsNullOrWhiteSpace(view.Diagnostic) && DateTime.UtcNow<due) await Task.Delay(25);
                        if(view.ReadyId!=id || view.ReadyLiveId!=expected ||
                            !view.HasThumbnail(id,row.character,outfit,out current) || current!=expected)
                            throw new InvalidDataException("Preview or thumbnail did not match "+(expected??id)+" "+view.Diagnostic);
                        rendered++;
                        if(i%20==0) Console.WriteLine("Rendered "+i+" "+id+" "+expected);
                    }
                    if(expected!=null) live++;
                } catch (Exception error) {
                    Console.WriteLine("FAIL "+i+" "+id+" "+row.module+" "+error.Message);
                    errors++;
                    if(errors>=5)break;
                }
            }
            Console.WriteLine("Interval "+start+" to "+stop+" errors "+errors+" rendered "+rendered+" reused "+reused+" live "+live);
            Environment.ExitCode=errors==0 ? 0:1;
            return;
        }
        for (int i=2;i<args.Length;i++) {
            string key=args[i];
            bool dress=!key.StartsWith("p");
            var actor=dress ? Array.Find(looks,x=>x.module.Contains("_"+key+"_")) :
                Array.Find(cards,x=>x.character.ToString("00")==key.Substring(1));
            if (actor==null || (dress && actor.card==null)) throw new Exception("Missing fixture "+key);
            string id=dress ? actor.card.id : actor.id;
            view.SelectCard(id,actor.character,dress);
            var limit=DateTime.UtcNow.AddSeconds(18);
            while(view.ReadyId!=id && String.IsNullOrWhiteSpace(view.Diagnostic) && DateTime.UtcNow<limit) await Task.Delay(35);
            if (view.ReadyId!=id) {
                if (browser.CoreWebView2!=null) {
                    Console.WriteLine(await browser.CoreWebView2.ExecuteScriptAsync("JSON.stringify([location.href,document.body.innerText,document.hidden,innerWidth,innerHeight])"));
                }
                throw new Exception(key+" failed "+view.Diagnostic);
            }
            await Task.Delay(420);
            using(var f=File.Create(Path.Combine(args[1],key+".png")))
                await browser.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png,f);
            Console.WriteLine("PASS "+key+" "+id+" "+(view.ReadyLiveId??"static"));
            if (i==2) {
                await browser.CoreWebView2.ExecuteScriptAsync("document.getElementById('home').click();document.getElementById('wave').click()");
                await Task.Delay(515);
                using(var f=File.Create(Path.Combine(args[1],"wave.png")))
                    await browser.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png,f);
            }
        }
    }
    [STAThread]
    static void Main(string[] args) {
        Application.EnableVisualStyles();
        Directory.CreateDirectory(args[1]);
        using (var form=new Form {StartPosition=FormStartPosition.Manual,Location=new Point(-4500,-4500),
            ShowInTaskbar=false,ClientSize=Icons(args[2]) ? new Size(260,260) : new Size(625,466)}) {
            var view=new ScspViewport(args[0],light,s=>{if (s!="")Console.WriteLine(s);});
            form.Controls.Add(view);
            form.Shown+=async delegate {
                try { await Exercise(args,view); }
                catch (Exception e) { Console.WriteLine(e); Environment.ExitCode=1; }
                finally { form.Close(); }
            };
            Application.Run(form);
        }
    }
}
