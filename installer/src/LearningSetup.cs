using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Learning=PhoenixSetup.Learning;

namespace PhoenixSetup {
 public sealed partial class LearningSetupForm:Form {
  string payload=Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"usb-payload");
  readonly string session;string keySession,key;bool busy,probing,closing,allowClose;readonly bool preview,manualNetwork;
  readonly ComboBox sticks=new ComboBox{DropDownStyle=ComboBoxStyle.DropDownList,Width=700},ports=new ComboBox{DropDownStyle=ComboBoxStyle.DropDownList,Width=700};
  readonly Label title=new Label{AutoSize=true,Font=new Font("Segoe UI",25,FontStyle.Bold),MaximumSize=new Size(930,0)},intro=new Label{AutoSize=true,MaximumSize=new Size(930,0),Font=new Font("Segoe UI",11)},detail=new Label{AutoSize=true,MaximumSize=new Size(930,0)},status=new Label{AutoSize=true,MaximumSize=new Size(930,0),ForeColor=Theme.Gold,Font=new Font("Segoe UI",11,FontStyle.Bold)},counts=new Label{AutoSize=true,MaximumSize=new Size(930,0)};
  readonly Button action=new Button{AutoSize=true,Tag=Theme.Primary},refresh=new Button{Text="Refresh",AutoSize=true},prepared=new Button{Text="Use this already prepared stick",AutoSize=true},resume=new Button{Text="Resume an interrupted installation",AutoSize=true},logs=new Button{Text="Open Logs",AutoSize=true},terminalButton=new Button{Text="Recovery terminal details",AutoSize=true,Enabled=false},stop=new Button{Text="Stop",AutoSize=true,Enabled=false};
  readonly CheckBox showLog=new CheckBox{Text="Show technical log",AutoSize=true};
  readonly TextBox network=new TextBox{Multiline=true,ReadOnly=true,Width=840,Height=210,Font=new Font("Consolas",12)},log=new TextBox{Multiline=true,ReadOnly=true,ScrollBars=ScrollBars.Vertical,Dock=DockStyle.Fill,Font=new Font("Consolas",9)};
  readonly ProgressBar progress=new ProgressBar{Style=ProgressBarStyle.Marquee,Width=700,Height=8,Visible=false};
  readonly PictureBox connectionDiagram=new PictureBox{Name="connectionDiagram",Image=ConnectionDiagram.Create(),SizeMode=PictureBoxSizeMode.Zoom,Width=840,Height=260,BackColor=Theme.Bg,TabStop=false,AccessibleName="DVR and PC rear Ethernet ports connected directly by a blue cable. No router."};
  readonly FlowLayoutPanel content=new FlowLayoutPanel{Dock=DockStyle.Fill,AutoScroll=true,AutoScrollMargin=new Size(0,48),FlowDirection=FlowDirection.TopDown,WrapContents=false,Padding=new Padding(28,28,28,48)};
  readonly Panel logPanel=new Panel{Dock=DockStyle.Bottom,Height=190,Visible=false};readonly System.Windows.Forms.Timer timer=new System.Windows.Forms.Timer{Interval=1500};
  Learning.AddressPlan plan;Learning.TemporaryAddress pcAddress;Learning.Firewall firewall;Learning.TestServer server;Learning.DhcpServer dhcp;string latestDhcp="";bool routerNetwork;
  EthernetInstallLink link;DeviceReview review;RecoveryAccess recovery;CancellationTokenSource cancel;int page;string latestBrowser="";
  public LearningSetupForm(bool preview=false,bool manualNetwork=false){
   this.preview=preview;this.manualNetwork=manualNetwork;Text="Phoenix Setup";Size=new Size(1080,820);MinimumSize=new Size(960,760);StartPosition=FormStartPosition.CenterScreen;Font=new Font("Segoe UI",10);BackColor=Theme.Bg;ForeColor=Theme.Fg;
   session=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Phoenix","SetupLogs",DateTime.Now.ToString("yyyyMMdd-HHmmss")+"-learning-"+Guid.NewGuid().ToString("N").Substring(0,6));keySession=session;if(!preview)Directory.CreateDirectory(session);
   PageSpacing.Add(content);logPanel.Controls.Add(log);Controls.Add(content);Controls.Add(logPanel);
   Add(new Label{Text="PHOENIX",AutoSize=true,ForeColor=Theme.Gold,Font=new Font("Segoe UI",10,FontStyle.Bold)});Add(title);Add(intro);Add(connectionDiagram);Add(network);Add(detail);Add(new Label{Text="Select PC Ethernet Adapter:",Name="adapterLabel",AutoSize=true});var selectors=new FlowLayoutPanel{AutoSize=true,Name="selectors"};selectors.Controls.AddRange(new Control[]{sticks,ports,refresh});Add(selectors);Add(progress);
   var primary=new FlowLayoutPanel{AutoSize=true,MaximumSize=new Size(950,0)};primary.Controls.AddRange(new Control[]{action,stop});Add(primary);Add(status);
   var tools=new FlowLayoutPanel{AutoSize=true,MaximumSize=new Size(950,0)};tools.Controls.AddRange(new Control[]{logs});Add(tools);
   Theme.Apply(this);log.BackColor=network.BackColor=Theme.Field;log.ForeColor=network.ForeColor=Theme.Fg;
   action.Click+=async(s,e)=>{if(page==0)await PrepareUsb(false);else if(page==1)await StartDiscovery();else if(page==2){embeddedPaused=false;await ConfigureBoot();}else if(page==3)await Install();};
   prepared.Click+=async(s,e)=>await PrepareUsb(true);refresh.Click+=async(s,e)=>{if(page==0)await RefreshUsb();else RefreshPorts();};
   stop.Click+=async(s,e)=>{if(busy||probing){if(cancel!=null)cancel.Cancel();Status("Stopping PC monitoring. Keep the DVR powered on.");}else{busy=true;State();try{if(link!=null){link.Dispose();link=null;}await Task.Run((Action)StopDiscovery);SetPage(1);Status("Connection stopped.");}finally{busy=false;State();}}};
   resume.Click+=async(s,e)=>{try{await Resume();}catch(Exception error){Status(error.Message);}};logs.Click+=(s,e)=>{if(!preview)System.Diagnostics.Process.Start("explorer.exe","\""+session+"\"");};
   terminalButton.Click+=(s,e)=>ShowTerminal();showLog.CheckedChanged+=(s,e)=>logPanel.Visible=showLog.Checked;
   timer.Tick+=async(s,e)=>{var active=server;var automatic=dhcp;if(active==null)return;counts.Text="Names learned: "+active.HostnameCount+"   Â·   DNS: "+active.DnsCount+"   Â·   HTTPS: "+active.TlsCount+"   Â·   Pages: "+active.PageCount;
    if(embedded&&page==1&&active.PageCount>0&&embeddedStage=="Waiting for the DVR to connect")EmbeddedStage("Found the DVR, checking existing setup");
    if((page==1||(page==2&&automatic!=null&&!automatic.HasConnection))&&!busy&&!probing&&automatic!=null){string message=automatic.Message;if(message!=latestDhcp){latestDhcp=message;Status(message);}State();}
    if(page==1&&!busy&&!probing){if(active.PageMessage!=""&&active.PageMessage!=latestBrowser){latestBrowser=active.PageMessage;Log("TV: "+latestBrowser);}if(manualNetwork||(automatic!=null&&active.ShellAttempted))await Probe();}
   };timer.Start();FormClosing+=OnClosing;SetPage(0);
   Shown+=async(s,e)=>{if(!preview&&!embedded){if(page==0)await RefreshUsb();else if(page==1){RefreshPorts();Status("Use your existing prepared USB when prompted. Connect the DVR and press Begin.");}}};
  }
  void Add(Control c){c.Margin=new Padding(0,0,0,15);content.Controls.Add(c);}
  void Ui(Action work){if(IsDisposed)return;if(InvokeRequired)Invoke(work);else work();}
  void Log(string text){
   string line=DateTime.Now.ToString("HH:mm:ss")+"  "+text;
   if(!preview)lock(session){try{File.AppendAllText(Path.Combine(session,"learning.log"),line+Environment.NewLine);}catch(IOException){}}
   if(IsHandleCreated&&!IsDisposed)try{BeginInvoke((Action)(()=>{if(log.TextLength>180000)log.Text=log.Text.Substring(log.TextLength-120000);log.AppendText(line+Environment.NewLine);}));}catch(InvalidOperationException){}
  }
  void Status(string text){Log(text);Ui(()=>{if(embedded)SetEmbeddedStatus(text);else status.Text=text;});}
  void State(){var automatic=dhcp;action.Enabled=!preview&&!busy&&!probing&&((page==0&&sticks.SelectedItem!=null)||(page==1&&server==null&&ports.SelectedItem!=null)||((page==2||page==3)&&(manualNetwork||(automatic!=null&&automatic.HasConnection))));refresh.Enabled=!busy&&!probing&&server==null;prepared.Enabled=!busy&&!preview&&sticks.SelectedItem!=null;ports.Enabled=!busy&&!probing&&server==null;sticks.Enabled=!busy;resume.Enabled=!busy&&!probing&&!preview;stop.Enabled=busy||probing||server!=null;progress.Visible=embedded?(server!=null&&page!=5):busy||probing;}
  public void SetPage(int value){
   if(value==3)value=2;page=value;sticks.Visible=value==0;ports.Visible=value==1;network.Visible=value==1&&manualNetwork;connectionDiagram.Visible=value==1&&!manualNetwork;detail.Visible=value==0||value==2;prepared.Visible=counts.Visible=false;refresh.Visible=value<=1;action.Visible=value<=2;stop.Visible=value<=4;content.Controls["adapterLabel"].Visible=value==1;content.Controls["selectors"].Visible=value<=1;
   switch(value){
    case 0:title.Text="1 - Getting Started";intro.Text="Plug a USB stick into the PC, all data on it will be erased, and it will need to be left in the DVR after installation is completed.\n\n"+(manualNetwork?"You will also need to modify the Network settings on your DVR. We will walk through that in the next step.":"You will also need to connect the DVR directly to this PC by Ethernet. We will walk through that in the next step.");detail.Text="Select the USB stick from the list below";action.Text="Continue";break;
    case 1:title.Text=manualNetwork?"2 - Update your DVR Network Settings":"2 - Connect your DVR";intro.Text=manualNetwork?"Access your DVRâ€™s Network Settings as shown below:":"\u2022 Ensure the DVR is powered off\n\u2022 Connect the DVR to the PC as shown below\n\u2022 Press Begin when ready\n\u2022 Power on the DVR";detail.Text="";action.Text="Begin";break;
    case 2:title.Text="3 - Get your DVR Ready";intro.Text="Your DVR is ready to be configured.";detail.Text="Insert the USB stick into the rear USB port of the DVR, and press Continue when ready.";action.Text="Continue";break;
    case 4:title.Text="Installing Phoenix";intro.Text="Keep the DVR powered on, the USB inserted and this window open.";detail.Text="";action.Text="";break;
    case 5:title.Text="Phoenix is installed";intro.Text="The USB stick must remain in the DVR. Remove it to restore the DVR to its old software.\n\nNow power off the DVR, ensure it is plugged into the TV and aerial, then power it back on to scan for channels.";detail.Text="";action.Text="";break;
   }if(embedded)LayoutEmbedded();State();
  }
  public void PreviewStage(int stage){SetPage(stage);if(stage==1){ports.Items.Add(new Learning.Adapter{Name="PC Ethernet"});ports.SelectedIndex=0;network.Text=NetworkSettings("192.168.77.2","255.255.255.0","192.168.77.1");}status.Text="Preview only. No device or network operation is performed.";}
  async Task RefreshUsb(){busy=true;State();try{var items=await Task.Run(()=>Usb.List(CancellationToken.None,Log));sticks.Items.Clear();foreach(var d in items)sticks.Items.Add(d);if(sticks.Items.Count>0)sticks.SelectedIndex=0;Status(items.Count==0?"Plug in a USB stick, then click Refresh.":"Choose the stick to prepare.");}catch(Exception e){Status(e.Message);}finally{busy=false;State();}}
  async Task PrepareUsb(bool existing){
   var disk=sticks.SelectedItem as UsbDisk;if(disk==null||busy)return;
   if(!existing&&MessageBox.Show(this,"Erase everything on "+disk+" and prepare Phoenix?","Prepare USB stick",MessageBoxButtons.YesNo,MessageBoxIcon.Warning)!=DialogResult.Yes)return;
   await Run(async token=>{await Task.Run(()=>{LearningRelease.RequireReviewedPayload(payload);if(existing){disk.Guard();LearningRelease.RequireReviewedPayload(disk.Drive+":\\");}else Usb.Prepare(disk,payload,true,token,Status);});SetPage(1);RefreshPorts();Status("USB ready. Safely eject it from the PC; leave it out of the DVR.");});
  }
  internal static string NetworkSettings(string address,string mask,string pc){
   string[] labels={"Connection type:","IP Version:","Mode:","IP address:","Netmask:","Gateway IP:","DNS Server 1:","DNS Server 2:"};
   string[] values={"Ethernet (wired)","IPv4","Manual",address,mask,pc,pc,"0.0.0.0"};
   var rows=new string[labels.Length];for(int i=0;i<rows.Length;i++)rows[i]=labels[i].PadRight(18)+values[i];
   return string.Join("\r\n",rows);
  }
  void RefreshPorts(){ports.Items.Clear();foreach(var a in Learning.Adapter.List())ports.Items.Add(a);if(ports.Items.Count>0)ports.SelectedIndex=0;plan=Learning.AddressPlan.Choose();network.Text=NetworkSettings(plan.Dvr.ToString(),plan.Mask.ToString(),plan.Pc.ToString());State();}
  static string PageHtml(){using(var s=Assembly.GetExecutingAssembly().GetManifestResourceStream("PhoenixSetup.LearningPage"))using(var r=new StreamReader(s))return r.ReadToEnd();}
  async Task StartDiscovery(){
   var a=ports.SelectedItem as Learning.Adapter;if(a==null)return;
   if(a.Wireless&&!manualNetwork)throw new IOException("DHCP setup requires a direct Ethernet connection.");
   routerNetwork=a.Wireless;
   latestDhcp=latestBrowser="";
   bool started=false;await Run(async token=>{await Task.Run(()=>{LearningRelease.RequireReviewedPayload(payload);token.ThrowIfCancellationRequested();pcAddress=new Learning.TemporaryAddress(a,plan,Log);token.ThrowIfCancellationRequested();firewall=new Learning.Firewall(a,plan,Application.ExecutablePath,Log,!manualNetwork);server=new Learning.TestServer(plan,"direct",PageHtml(),Log);server.Start();token.ThrowIfCancellationRequested();if(!manualNetwork){dhcp=new Learning.DhcpServer(a,plan,Log);dhcp.Start();}token.ThrowIfCancellationRequested();});started=true;action.Text="Waiting for your DVRâ€¦";Status(manualNetwork?"Enter the displayed network settings on the DVR and restart it normally. Leave USB out. Waiting for the direct terminalâ€¦":"Automatic network setup is ready. Keep the DVR on Automatic / DHCP; restart it normally if needed. Leave USB out. Waiting for your DVRâ€¦");});
   if(!started){busy=true;State();try{await Task.Run((Action)StopDiscovery);}finally{busy=false;State();}}
  }
  EthernetAdapter SelectedAdapter(){var selected=ports.SelectedItem as Learning.Adapter;var adapter=EthernetAdapter.List().Find(a=>selected!=null&&a.Id==selected.Id);if(adapter==null)throw new IOException("The selected Ethernet port is unavailable.");return adapter;}
  async Task Probe(){
   probing=true;State();EthernetInstallLink candidate=null;Exception embeddedError=null;
   try{
    cancel=new CancellationTokenSource();var adapter=SelectedAdapter();var automatic=dhcp;
    if(routerNetwork&&(server==null||!server.ShellAttempted))return;
    if(!manualNetwork){
     var active=server;if(automatic==null||active==null||!active.ShellAttempted)return;
     if(!automatic.HasConnection)await Task.Run(()=>automatic.ObserveConnectedPeer());
     automatic.RequireHealthy();
    }
    cancel.Token.ThrowIfCancellationRequested();
    bool open=await Task.Run(()=>{try{using(var c=DirectSocket.Connect(adapter,plan.Pc.ToString(),plan.Dvr.ToString(),2323,500,cancel.Token))return c.Connected;}catch(OperationCanceledException){throw;}catch(IOException){return false;}catch(SocketException){return false;}catch(TimeoutException){return false;}});
    if(!open)return;if(embedded)EmbeddedStage("Configuring to install Phoenix");candidate=new EthernetInstallLink(adapter,new DiscoveredBox{Address=plan.Dvr.ToString()},Path.Combine(session,"ethernet-device"),Status,cancel.Token);
    review=await Task.Run(()=>candidate.InspectStock(plan.Pc.ToString()));link=candidate;candidate=null;SetPage(2);Status("DVR verified. Original settings are backed up. Ready to configure USB boot.");
   }catch(Exception e){Status("DVR connected, but its checks did not pass: "+e.Message);if(embedded&&!(e is OperationCanceledException))embeddedError=e;}finally{if(candidate!=null)candidate.Dispose();probing=false;State();}
   if(embeddedError!=null){MessageBox.Show(this,"The DVR connected, but its checks did not pass. Nothing further will be configured. See Open Logs for details.","Setup needs attention",MessageBoxButtons.OK,MessageBoxIcon.Information);await StopEmbeddedCore();return;}
   if(embedded&&link!=null&&page==2&&!embeddedPaused)ContinueEmbedded();
  }
  async Task ConfigureBoot(){await Run(async token=>{if(!manualNetwork){if(dhcp==null)throw new IOException("Automatic network service is unavailable. Stop and begin again.");dhcp.RequireHealthy();}SetPage(4);link.SetCancellation(token);if(!link.StockBootPrepared)await Task.Run(()=>link.PrepareStockBoot(payload));await InstallCore(token);});}
  string RecoveryKey(CancellationToken token){if(key==null)key=MaintenanceKeys.ReuseOrGenerate(keySession,token);return key;}
  string Configuration(Dictionary<string,object> evt,CancellationToken token){
   string answer=null;
   if(Convert.ToString(evt["event"])=="need-storage"){
    Ui(()=>{using(var d=new StorageDialog(evt))if(d.ShowDialog(this)==DialogResult.OK)answer=d.Result;});return answer??Json.Write(new{request_id=Convert.ToString(evt["request_id"]),cancel=true});
   }
   Ui(()=>{using(var d=new ConfigDialog(Convert.ToString(evt["free_gib"])+" GB free on the storage drive",true))if(d.ShowDialog(this)==DialogResult.OK)answer=d.Result;});
   if(answer==null)return null;token.ThrowIfCancellationRequested();var config=Json.Read<Dictionary<string,object>>(answer);config["authorized_key"]=RecoveryKey(token);return Json.Write(config);
  }
  void HandleEvent(Dictionary<string,object> evt){
   string kind=Convert.ToString(evt["event"]);if(embedded)embeddedStage="Installing Phoenix";Status(evt.ContainsKey("message")?Convert.ToString(evt["message"]):kind);
   if(kind=="terminal-access"&&evt.ContainsKey("access")){recovery=Json.Read<RecoveryAccess>(Json.Write(evt["access"]));Ui(()=>terminalButton.Enabled=recovery!=null&&recovery.Valid);if(recovery!=null&&recovery.Valid){File.WriteAllText(Path.Combine(session,"recovery-connection.txt"),recovery.Instructions(Path.Combine(keySession,"keys","maintenance_ed25519")));link.SaveRecoverySession(new ExistingInstallationException("Setup environment access"){Access=recovery},keySession,session);}}
   if(kind=="complete"){File.WriteAllText(Path.Combine(session,"installation-receipt.json"),Json.Write(evt));try{UsbBoot.SaveFromReceipt(evt);}catch(IOException e){Log("Phoenix completed; PC USB-backup save failed: "+e.Message);}}
  }
  bool Retry(Dictionary<string,object> evt){
   bool result=false;string message=Convert.ToString(evt["message"]);if(evt.ContainsKey("access")){recovery=Json.Read<RecoveryAccess>(Json.Write(evt["access"]));Ui(()=>terminalButton.Enabled=recovery!=null&&recovery.Valid);}
   string code=Convert.ToString(evt["code"]);
   if(code=="installer-paused"&&(!evt.ContainsKey("restartable")||!Convert.ToBoolean(evt["restartable"]))){
    Status(message+" Recovery is available; this installer process will not be restarted.");
    using(cancel.Token.Register(()=>{})){while(!cancel.IsCancellationRequested)Thread.Sleep(100);}return false;
   }
   Ui(()=>{using(var d=new RepairDialog(message,evt.ContainsKey("can_remove_existing")&&Convert.ToBoolean(evt["can_remove_existing"]))){var choice=d.ShowDialog(this);result=choice==DialogResult.Retry||choice==DialogResult.Yes;if(choice==DialogResult.Yes)evt["remove_existing"]=true;}});return result;
  }
  async Task Install(){await Run(InstallCore);}
  async Task InstallCore(CancellationToken token){SetPage(4);link.SetCancellation(token);await Task.Run(()=>link.ContinueStockInstall(payload,evt=>Configuration(evt,token),HandleEvent,()=>RecoveryKey(token),Retry));link.Dispose();link=null;await Task.Run((Action)StopDiscovery);SetPage(5);Status("Installation complete.");if(embedded&&EmbeddedCompleted!=null)EmbeddedCompleted();}
  async Task Resume(){
   string path;using(var d=new OpenFileDialog{Title="Select the saved Alpine resume.json",Filter="Saved setup|resume.json",InitialDirectory=Path.GetDirectoryName(session)}){if(d.ShowDialog(this)!=DialogResult.OK)return;path=d.FileName;}
   var saved=ResumeRecord.Load(path);if(saved.State=="awaiting-usb"){Status("This DVR had not been rebooted. Start the stock connection again, then insert the stick when asked.");return;}
   await Run(async token=>{if(link!=null)link.Dispose();await Task.Run((Action)StopDiscovery);keySession=saved.SessionDirectory;key=null;var adapter=saved.ResolveAdapter(EthernetAdapter.List());link=new EthernetInstallLink(adapter,new DiscoveredBox{Address=saved.DeviceAddress},Path.Combine(session,"ethernet-resumed"),Status,token);SetPage(4);await Task.Run(()=>link.Reconnect(saved,path,evt=>Configuration(evt,token),HandleEvent,()=>RecoveryKey(token),Retry));link.Dispose();link=null;SetPage(5);Status("Installation complete.");});
  }
  void ShowTerminal(){if(recovery==null||!recovery.Valid)return;using(var d=new Form{Text="Setup environment terminal",Size=new Size(850,420),StartPosition=FormStartPosition.CenterParent}){var t=new TextBox{Multiline=true,ReadOnly=true,Dock=DockStyle.Fill,ScrollBars=ScrollBars.Vertical,Text=recovery.Instructions(Path.Combine(keySession,"keys","maintenance_ed25519"))+"\r\n\r\n"+recovery.PowerShellCommand(Path.Combine(keySession,"keys","maintenance_ed25519"))};d.Controls.Add(t);d.ShowDialog(this);}}
  async Task Run(Func<CancellationToken,Task> work){
   if(busy||probing)return;busy=true;cancel=new CancellationTokenSource();State();
   try{await work(cancel.Token);}catch(Exception e){Status(e is OperationCanceledException?"Stopped. The DVR may still be running its installer. Keep it powered on; keep the logs for recovery.":e.Message);if(link!=null&&!link.StockRebootRequested){if(embedded)embeddedPaused=true;SetPage(2);}if(link!=null&&link.StockRebootRequested)SetPage(4);if(embedded&&!(e is OperationCanceledException))MessageBox.Show(this,e.Message,"Setup needs attention",MessageBoxButtons.OK,MessageBoxIcon.Information);}
   finally{busy=false;State();}
  }
  void StopDiscovery(){var d=dhcp;dhcp=null;if(d!=null)d.Dispose();var s=server;server=null;if(s!=null)s.Dispose();if(firewall!=null){firewall.Dispose();firewall=null;}if(pcAddress!=null){try{pcAddress.Dispose();pcAddress=null;}catch(Exception e){Log("PC address cleanup needs attention: "+e.Message);}}}
  protected override void Dispose(bool disposing){if(disposing){timer.Stop();timer.Dispose();var image=connectionDiagram.Image;connectionDiagram.Image=null;if(image!=null)image.Dispose();}base.Dispose(disposing);}
  async void OnClosing(object sender,FormClosingEventArgs e){if(allowClose)return;if(preview){timer.Stop();allowClose=true;return;}e.Cancel=true;if(closing)return;if(busy||probing){if(cancel!=null)cancel.Cancel();Status("Stopping monitoring; close again when the current check has stopped.");return;}closing=true;timer.Stop();if(link!=null){link.Dispose();link=null;}await Task.Run((Action)StopDiscovery);allowClose=true;Close();}
 }
}
