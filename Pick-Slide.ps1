$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Windows.Forms
$owner = [Windows.Forms.Form]::new()
$owner.TopMost = $true
$dialog = [Windows.Forms.OpenFileDialog]::new()
$dialog.Title = 'Open a public whole-slide image'
$dialog.Filter = 'Whole-slide images|*.svs;*.tif;*.tiff;*.ndpi;*.scn;*.mrxs;*.bif;*.czi;*.dcm;*.svslide|All files|*.*'
try {
    if ($dialog.ShowDialog($owner) -eq [Windows.Forms.DialogResult]::OK) {
        [Console]::WriteLine($dialog.FileName)
    }
} finally {
    $dialog.Dispose()
    $owner.Dispose()
}
