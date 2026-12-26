using System;
using System.Globalization;
using System.IO;
using System.Collections.Generic;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Forms;

// Version checks are read-only. An index update is independent of a game data download.
internal static class MasterAgeNotice
{
    internal sealed class Notice {
        public string Key, Text;
    }
    static string acknowledged;

    static string ReadDate(string path, string key) {
        try {
            if (!File.Exists(path) || new FileInfo(path).Length > 1024 * 1024) return null;
            var file = File.ReadAllText(path, Encoding.UTF8);
            var row = new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(file);
            object value;
            return row != null && row.TryGetValue(key, out value) ? value as string : null;
        } catch (Exception) { return null; }
    }

    static DateTime DateOf(string value) {
        DateTimeOffset stamp;
        if (String.IsNullOrWhiteSpace(value)) return DateTime.MinValue;
        if (!DateTimeOffset.TryParse(value, CultureInfo.InvariantCulture,
                DateTimeStyles.AssumeUniversal | DateTimeStyles.AdjustToUniversal, out stamp))
            return DateTime.MinValue;
        return stamp.UtcDateTime.Date;
    }

    internal static Notice Inspect(string data, string game) {
        if (String.IsNullOrWhiteSpace(data) || String.IsNullOrWhiteSpace(game)) return null;
        string exe = Path.Combine(game, "gakumas.exe");
        if (!File.Exists(exe)) return null;
        string manifest = Path.Combine(data, "bootstrap-master.json");
        string index = Path.Combine(data, "public-master-index.json");
        var local = DateOf(ReadDate(manifest, "published_at"));
        var catalog = DateOf(ReadDate(index, "published"));
        var client = File.GetLastWriteTimeUtc(exe).Date;
        if (local == DateTime.MinValue && catalog == DateTime.MinValue &&
            !File.Exists(manifest) && !File.Exists(index)) return null;
        if (local != DateTime.MinValue && local >= catalog && local >= client) return null;
        string summary = local == DateTime.MinValue ? "本地清单的发布日期无法确认" :
            "本地清单的日期早于游戏文件或培育索引";
        string details = "本地清单　" + Show(local) + "\n培育索引　" + Show(catalog)
                       + "\n游戏文件　" + Show(client) + "（修改日期）";
        return new Notice {
            Key = Path.GetFullPath(game) + "\n" + details,
            Text = summary + "。\n\n" + details + "\n\n这些日期只能提示版本差异。若游戏提示重新下载，请先核对资源版本并备份。"
                + "\n\n继续本地启动？选「否」将停在启动器，不改动游戏文件。"
        };
    }

    static string Show(DateTime dt) {
        return dt == DateTime.MinValue ? "未知" : dt.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture);
    }

    internal static bool Accept(IWin32Window owner, string data, string game) {
        Notice notice;
        try {
            notice = Inspect(data, game);
        } catch (Exception) {
            MessageBox.Show(owner, "无法核对游戏目录与清单，请检查游戏路径。", "资源版本",
                MessageBoxButtons.OK, MessageBoxIcon.Warning);
            return false;
        }
        if (notice == null || notice.Key == acknowledged) return true;
        if (MessageBox.Show(owner, notice.Text, "请核对资源版本", MessageBoxButtons.YesNo,
                MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2) != DialogResult.Yes) return false;
        acknowledged = notice.Key;
        return true;
    }
}
