// Build with the .NET Framework 4.x C# compiler:
// csc /nologo /codepage:65001 /optimize+ /target:winexe CopySelectedNEF.cs
using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

public sealed class NefPlan
{
    static readonly StringComparer Names = StringComparer.OrdinalIgnoreCase;
    public readonly List<string> Sources = new List<string>();
    public readonly List<string> Details = new List<string>();
    public string Output { get; private set; }
    public int Jpegs, Nefs, DuplicateJpegs, Missing, Ambiguous, Existing;
    public long Bytes;

    static string Folder(string text, bool mustExist)
    {
        string path = text.Trim().Trim('"');
        if (String.IsNullOrWhiteSpace(path)) throw new ArgumentException("请填写三个目录。");
        path = Path.GetFullPath(path);
        if (path.Length > Path.GetPathRoot(path).Length)
            path = path.TrimEnd(Path.DirectorySeparatorChar);
        if (File.Exists(path)) throw new IOException("这里需要填写目录，当前是文件  " + path);
        if (mustExist && !Directory.Exists(path)) throw new DirectoryNotFoundException("无法打开目录  " + path);
        return path;
    }

    // Never descend into directory links or a previous export under the NEF root.
    static IEnumerable<FileInfo> Files(string root, string exclude)
    {
        var todo = new Stack<DirectoryInfo>();
        todo.Push(new DirectoryInfo(root));
        while (todo.Count != 0)
        {
            foreach (var entry in todo.Pop().EnumerateFileSystemInfos())
            {
                if ((entry.Attributes & FileAttributes.ReparsePoint) != 0) continue;
                var dir = entry as DirectoryInfo;
                if (dir == null) yield return (FileInfo)entry;
                else if (!Names.Equals(dir.FullName, exclude)) todo.Push(dir);
            }
        }
    }

    public static NefPlan Scan(string jpgFolder, string nefFolder, string outputFolder)
    {
        var plan = new NefPlan();
        string jpg = Folder(jpgFolder, true), nef = Folder(nefFolder, true);
        plan.Output = Folder(outputFolder, false);
        if (Names.Equals(nef, plan.Output))
            throw new ArgumentException("输出目录不能与 NEF 原片目录相同。");

        var selected = new SortedSet<string>(Names);
        foreach (var file in Files(jpg, null))
        {
            if (!Names.Equals(file.Extension, ".jpg") && !Names.Equals(file.Extension, ".jpeg")) continue;
            plan.Jpegs++;
            if (!selected.Add(Path.GetFileNameWithoutExtension(file.Name))) plan.DuplicateJpegs++;
        }
        if (plan.Jpegs == 0) throw new IOException("所选目录及子目录中没有 JPG 或 JPEG 文件。");

        var index = new Dictionary<string, List<FileInfo>>(Names);
        foreach (var file in Files(nef, plan.Output))
        {
            if (!Names.Equals(file.Extension, ".nef")) continue;
            plan.Nefs++;
            string key = Path.GetFileNameWithoutExtension(file.Name);
            if (!selected.Contains(key)) continue;
            List<FileInfo> matches;
            if (!index.TryGetValue(key, out matches)) index.Add(key, matches = new List<FileInfo>());
            matches.Add(file);
        }
        foreach (var key in selected)
        {
            List<FileInfo> matches;
            if (!index.TryGetValue(key, out matches))
            {
                plan.Missing++;
                plan.Details.Add("未找到    " + key + ".NEF");
            }
            else if (matches.Count > 1)
            {
                plan.Ambiguous++;
                plan.Details.Add("重名跳过    " + key + ".NEF");
                foreach (var match in matches) plan.Details.Add("    " + match.FullName);
            }
            else
            {
                var file = matches[0];
                string dest = Path.Combine(plan.Output, file.Name);
                if (File.Exists(dest) || Directory.Exists(dest))
                {
                    plan.Existing++;
                    plan.Details.Add("已存在，跳过    " + file.Name);
                    continue;
                }
                plan.Sources.Add(file.FullName);
                plan.Bytes += file.Length;
            }
        }
        return plan;
    }

    public string Summary()
    {
        return String.Format("已选 JPG {0} 张（重复 {1} 张）    扫描 NEF {2} 张    待复制 {3} 张（{4:N2} GiB）" +
            Environment.NewLine + "未找到 {5}    多个同名原片 {6}    输出已存在 {7}",
            Jpegs, DuplicateJpegs, Nefs, Sources.Count, Bytes / 1073741824.0, Missing, Ambiguous, Existing);
    }

    public void CopyOne(int index)
    {
        string source = Sources[index];
        string final = Path.Combine(Output, Path.GetFileName(source));
        Directory.CreateDirectory(Output);
        string temp = Path.Combine(Output, ".nef-" + Guid.NewGuid().ToString("N") + ".part");
        bool created = false;
        try
        {
            using (var input = File.OpenRead(source))
            using (var hash = SHA256.Create())
            {
                using (var output = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                {
                    created = true;
                    byte[] buffer = new byte[1024 * 1024];
                    int n;
                    while ((n = input.Read(buffer, 0, buffer.Length)) > 0)
                    {
                        hash.TransformBlock(buffer, 0, n, null, 0);
                        output.Write(buffer, 0, n);
                    }
                    hash.TransformFinalBlock(buffer, 0, 0);
                    output.Flush(true);
                }
                using (var copy = File.OpenRead(temp))
                using (var verify = SHA256.Create())
                    if (!hash.Hash.SequenceEqual(verify.ComputeHash(copy)))
                        throw new IOException("副本校验失败");
                File.SetLastWriteTimeUtc(temp, File.GetLastWriteTimeUtc(source));
                // Same-directory rename refuses to overwrite even if a file appeared after preview.
                File.Move(temp, final);
                created = false;
            }
        }
        finally { if (created) File.Delete(temp); }
    }
}

sealed class CopySelectedNEF : Form
{
    readonly TextBox[] paths = new TextBox[3];
    readonly Button preview = new Button(), copy = new Button(), stop = new Button();
    readonly Label summary = new Label();
    readonly TextBox details = new TextBox();
    readonly ProgressBar progress = new ProgressBar();
    readonly Panel inputs = new Panel();
    bool busy, stopping;

    [STAThread]
    static void Main()
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new CopySelectedNEF());
    }

    CopySelectedNEF()
    {
        Font = new Font("Microsoft YaHei UI", 10);
        Text = "按已选 JPG 复制 NEF";
        StartPosition = FormStartPosition.CenterScreen;
        ClientSize = new Size(760, 520);
        MinimumSize = Size;
        var wide = AnchorStyles.Top | AnchorStyles.Left | AnchorStyles.Right;
        var right = AnchorStyles.Top | AnchorStyles.Right;
        inputs.SetBounds(20, 18, 720, 166);
        inputs.Anchor = wide;
        Controls.Add(inputs);
        string[] names = { "已选 JPG", "全部 NEF", "输出目录" };
        for (int i = 0; i < names.Length; i++)
        {
            int y = i * 42;
            var label = new Label { Text = names[i], AutoSize = true, Location = new Point(0, y + 6) };
            var field = paths[i] = new TextBox { AllowDrop = true, Anchor = wide };
            field.SetBounds(98, y + 3, 533, 28);
            field.DragEnter += (s, e) => {
                if (e.Data.GetDataPresent(DataFormats.FileDrop)) e.Effect = DragDropEffects.Copy;
            };
            field.DragDrop += (s, e) => {
                var files = e.Data.GetData(DataFormats.FileDrop) as string[];
                if (files != null && files.Length == 1 && Directory.Exists(files[0])) field.Text = files[0];
            };
            field.TextChanged += (s, e) => { summary.Text = ""; details.Clear(); progress.Value = 0; };
            var browse = new Button { Text = "浏览…", Anchor = right };
            browse.SetBounds(642, y, 78, 32);
            browse.Click += (s, e) => {
                using (var picker = new FolderBrowserDialog { Description = "选择" + label.Text + "目录",
                    ShowNewFolderButton = field == paths[2], SelectedPath = field.Text })
                    if (picker.ShowDialog(this) == DialogResult.OK) field.Text = picker.SelectedPath;
            };
            inputs.Controls.AddRange(new Control[] { label, field, browse });
        }
        inputs.Controls.Add(new Label { Text = "包含子目录，按主文件名匹配，忽略大小写。只复制 NEF，重名或已存在时跳过。",
            AutoSize = true, ForeColor = Color.DimGray, Location = new Point(0, 131) });
        preview.Text = "预览匹配";
        preview.SetBounds(20, 184, 110, 36);
        copy.Text = "复制 NEF…";
        copy.SetBounds(140, 184, 126, 36);
        stop.Text = "停止";
        stop.SetBounds(276, 184, 80, 36);
        stop.Enabled = false;
        preview.Click += (s, e) => Run(false);
        copy.Click += (s, e) => Run(true);
        stop.Click += (s, e) => { stopping = true; stop.Enabled = false; summary.Text = "完成当前文件后停止…"; };
        summary.SetBounds(20, 234, 720, 53);
        summary.Anchor = wide;
        summary.Text = "可以粘贴路径或拖入文件夹。预览不会创建文件，复制前会再次确认。";
        progress.SetBounds(20, 287, 720, 12);
        progress.Anchor = wide;
        details.Multiline = details.ReadOnly = true;
        details.ScrollBars = ScrollBars.Both;
        details.WordWrap = false;
        details.BackColor = SystemColors.Window;
        details.SetBounds(20, 314, 720, 186);
        details.Anchor = wide | AnchorStyles.Bottom;
        Controls.AddRange(new Control[] { preview, copy, stop, summary, progress, details });
        FormClosing += (s, e) => { if (busy) { e.Cancel = true; stop.PerformClick(); } };
    }

    async void Run(bool write)
    {
        if (busy) return;
        busy = true;
        stopping = inputs.Enabled = preview.Enabled = copy.Enabled = false;
        progress.Value = 0;
        details.Clear();
        summary.Text = "正在匹配文件名…";
        try
        {
            var p = paths.Select(field => field.Text).ToArray();
            var plan = await Task.Run(() => NefPlan.Scan(p[0], p[1], p[2]));
            int count = plan.Sources.Count;
            summary.Text = plan.Summary();
            details.Lines = plan.Details.Concat(plan.Sources.Select(src => "待复制    " + src)).ToArray();
            if (!write || count == 0) return;
            if (MessageBox.Show(this, plan.Summary() + "\r\n\r\n确认复制到以下目录？\r\n" + plan.Output,
                "确认复制", MessageBoxButtons.OKCancel, MessageBoxIcon.Question) != DialogResult.OK) return;
            stop.Enabled = true;
            progress.Maximum = count;
            int done = 0, failed = 0;
            for (int i = 0; i < count && !stopping; i++)
            {
                string name = Path.GetFileName(plan.Sources[i]);
                summary.Text = String.Format("正在复制并校验 {0} / {1}    {2}", i + 1, count, name);
                try { await Task.Run(() => plan.CopyOne(i)); done++; }
                catch (Exception ex) { plan.Details.Add("复制失败    " + name + "    " + ex.Message); failed++; }
                progress.Value = i + 1;
            }
            details.Lines = plan.Details.ToArray();
            summary.Text = String.Format("已复制并校验 {0} 张    失败 {1}    未执行 {2}    跳过 {3}    未找到 {4}\r\n{5}",
                done, failed, count - done - failed, plan.Ambiguous + plan.Existing, plan.Missing, plan.Output);
        }
        catch (Exception ex) { summary.Text = "操作未完成，请检查下方提示。"; details.Text = ex.Message; }
        finally
        {
            busy = stop.Enabled = false;
            inputs.Enabled = preview.Enabled = copy.Enabled = true;
        }
    }
}
