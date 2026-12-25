import os, tempfile, time, sys
from pathlib import Path
temp = tempfile.TemporaryDirectory()
os.environ["QT_QPA_PLATFORM"]="offscreen"
os.environ["XDG_CONFIG_HOME"]=temp.name
sys.path.insert(0,str(Path(__file__).parent/'src'))
import ui,model,lcsc_lookup,camera_scan,cv2,numpy as np
from normalize import normalize_component
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt,QItemSelectionModel
from PySide6.QtWidgets import QApplication,QMessageBox
model.DATA_DIR=Path(temp.name)
model.DB_PATH=model.DATA_DIR/'temp.db'
app=QApplication([])
w=ui.MainWindow()
w.show()
QMessageBox.question=lambda *a: QMessageBox.Yes
errors=[]
QMessageBox.warning=lambda *a:errors.append(a[2])
for note,cat,name in [('24.000000MHZ 12PF 10PPM 编带','U','晶振 24MHz'),('8MHz ±30ppm 12pF 编带','U','晶振 8MHz'),('32.768kHz 6pF','U','晶振 32.768kHz'),('12pF 50V','C','12pF'),('贴片电阻 10kΩ','R',None)]:
 d=normalize_component(dict(notes=note,comment='XX',value='XX'))
 print(d)
 assert d['category']==cat and (not name or d['comment']==name)
 model.add_component(d)
p=dict(supplier_part='C101',comment='abc',stock_qty=3)
model.apply_import('purchase',[p,dict(p,stock_qty=7)])
assert model.find_match(p)['stock_qty']==10 and len(model.list_components())==6
assert not model.find_match(dict(p,supplier_part='C102'))
w.load_data()
t=w.table;m=t.model()
t.setFocus()
app.processEvents()
for order in (Qt.AscendingOrder,Qt.DescendingOrder):
 t.sortByColumn(5,order)
 t.setCurrentIndex(m.index(1,0))
 before=[m.item(i,0).data(Qt.UserRole) for i in range(m.rowCount())]
 w.delete_items()
 assert [m.item(i,0).data(Qt.UserRole) for i in range(m.rowCount())]==before[:1]+before[2:]
 assert t.horizontalHeader().sortIndicatorSection()==5 and t.horizontalHeader().sortIndicatorOrder()==order
t.setCurrentIndex(m.index(0,0))
QTest.keyClick(t,Qt.Key_C,Qt.ControlModifier)
assert app.clipboard().text()==m.item(0,0).text()
def paste(text):
 t.clearSelection()
 t.setCurrentIndex(m.index(0,2))
 app.clipboard().setText(text)
 QTest.keyClick(t,Qt.Key_V,Qt.ControlModifier)
paste("xyz\t123\r\nxyz2\t124\r\n")
assert m.item(0,2).text()=='xyz' and m.item(1,3).text()=='124'
paste('bad\t4\ninvalid\tno')
w.load_data()
assert m.item(0,2).text()=='xyz' and len(errors)==1
print('Qt clipboard, sort, batch, rollback OK')
def fake(part):
 time.sleep(.4)
 return dict(manufacturer='brand',description='8MHz ±30ppm 12pF')
lcsc_lookup.lookup=fake
s=ui.ScanDialog(w)
s.show()
app.processEvents()
start=time.monotonic()
for i in (1,2,2,3):
 s.on_camera_decoded('{pc:C%d,pm:XX,qty:10}'%i)
elapsed=time.monotonic()-start
print('scan elapsed',elapsed)
assert len(s._pending)==3 and elapsed<.35
s.preview_model.item(0,2).setText('mybrand')
s.preview.selectRow(1)
s.delete_selected()
for _ in range(80):
 app.processEvents()
 time.sleep(.01)
assert s._pending[0]['component']['manufacturer']=='mybrand' and s._pending[1]['component']['manufacturer']=='brand'
s.reject()
qr=cv2.QRCodeEncoder_create().encode('{pc:C123,qty:10}')
frame=cv2.cvtColor(cv2.resize(qr,None,fx=8,fy=8,interpolation=cv2.INTER_NEAREST),cv2.COLOR_GRAY2BGR)
assert camera_scan.decode_qr(frame)=='{pc:C123,qty:10}'
print('OK')
