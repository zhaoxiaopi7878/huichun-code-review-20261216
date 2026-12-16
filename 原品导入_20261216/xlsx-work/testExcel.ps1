$ErrorActionPreference='Stop'
$x=New-Object -ComObject Excel.Application
$x.Visible=$false
$x.AutomationSecurity=3
$x.DisplayAlerts=$false
$x.EnableEvents=$false
try {
 $b=$x.Workbooks.Open((Resolve-Path 'integrated.xlsx').Path,0,$true)
 "opened $($b.Worksheets.Count) sheets, repair mode $($b.RepairMode)"
 if($b.RepairMode -or $b.Worksheets.Count -ne 7){throw 'failed to open'}
 $main=$b.Worksheets.Item(1); $attr=$b.Worksheets.Item(2);$sens=$b.Worksheets.Item(3);$cat=$b.Worksheets.Item(4);$opt=$b.Worksheets.Item(5);$find=$b.Worksheets.Item(6)
 $x.CalculateFull()
 foreach ($s in $b.Worksheets){$s.Activate(); "$($s.Name) / freeze $($x.ActiveWindow.SplitColumn),$($x.ActiveWindow.SplitRow) / filters $($s.AutoFilterMode) / tables $($s.ListObjects.Count)"}
 "count="+$main.Range('D6').Text
 if ($main.Range('D6').Value2 -ne 29 -or $attr.Range('C6').Value2 -ne $main.Range('C6').Value2) {throw 'Unexpected data'}
 foreach($f in @('B6','D6','E6','E10','E6939')){"$f => "+$attr.Range($f).Validation.Formula1+' / '+$attr.Range($f).Validation.Value}
 if ($attr.Range("E10").Validation.Value -ne $true) {throw 'Picker not valid.'}
 $attr.Activate();$attr.Range('E10').Select()
 $attr.Range('E10').Value2='测试不存在选项'
 $x.CalculateFull()
 "invalid check = "+$attr.Range("E10").Validation.Value+' input '+$attr.Range("E10").Value2
 "selection: "+$attr.Evaluate('=MATCH(D10,AttributeKeys,0)')+' '+$attr.Evaluate('=COUNTIF(INDEX(AttributeValues,0,MATCH($D10,AttributeKeys,0)),E10)')
 "filter buttons: "+$attr.ListObjects.Item(1).ShowAutoFilter
 $check=$attr.Range("E10")
 "range type="+$check.Validation.Type+' / '+$check.Validation.InCellDropdown
 $found=$attr.Evaluate($check.Validation.Formula1)
 "found="+$found.Address()+' '+$found.Cells.Item(2,1).Value2
 $attr.Range("E10").Validation.ShowError=$true
 $attr.Range("E10").Validation.IgnoreBlank=$false
 $attr.Range("B6939").Value2='不存在'
 "B check "+$attr.Range("B6939").Validation.Value
 $attr.Range("B6939").Value2=$main.Range("B261").Value2
 $attr.Range("E10").Value2='测试不存在选项2'
 "invalid show error = "+$attr.Range("E10").Validation.Value
 $main.Range('C6').Value2='测试商品'
 $attr.Range('B6').Value2=$main.Range('B7').Value2
 $find.Range('B2').Value2='篮球'
 $opt.Range('J3').Value2='泡沫'
 $x.CalculateFull()
 "name="+$sens.Range('C6').Text+' / '+$cat.Range('C6').Text
 "count="+$main.Range('D6').Text+' / '+$main.Range('D7').Text
 "search="+$find.Range('E5').Text
 if ($main.Range('D6').Value2 -ne 28 -or $main.Range('D7').Value2 -ne 44 -or $sens.Range('C6').Value2 -ne '测试商品' -or $cat.Range('C6').Value2 -ne '测试商品') {throw 'Recalc failed'}
 if ($find.Range('E5').Value2 -notlike '*篮球*' -or $opt.Range('B11').Value2 -notlike '*物品形式=泡沫*'){throw 'Original helper failure'}
 'Excel functional tests OK'
} finally {
 if ($b){$b.Close($false)}
 $x.Quit()
 [void][Runtime.Interopservices.Marshal]::FinalReleaseComObject($x)
}
