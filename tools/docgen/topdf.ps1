param([string]$in, [string]$out)
$w = New-Object -ComObject Word.Application
$w.Visible = $false
$d = $w.Documents.Open($in)
foreach ($t in $d.TablesOfContents) { $t.Update() }
$d.Save()
$d.ExportAsFixedFormat($out, 17)
$n = $d.ComputeStatistics(2)
$d.Close()
$w.Quit()
"pages=$n"
