using System;
using System.Drawing;
using System.Linq;
using System.Threading.Tasks;
using System.Windows.Forms;
using Learning=PhoenixSetup.Learning;

namespace PhoenixSetup {
 public sealed partial class MainForm {
  bool legacyInstall,automaticActive;
  readonly CheckBox noEthernet=new CheckBox{Text="My PC does not have ethernet",AutoSize=true};
  readonly Label wifiSettings=new Label{AutoSize=true,MaximumSize=new Size(760,0),Font=new System.Drawing.Font("Consolas",10),Padding=new Padding(16,8,16,8)};
  Control wifiSettingsStep,wifiReconnect,networkRequirement,connectPowerOff;
  Learning.AddressPlan wifiPlan;
  bool WifiFlow{get{return noEthernet.Checked&&!legacyInstall;}}
  Control remoteRequirement,legacySwitch,legacyPower,cableInstruction;
  PictureBox connectArt;
  FlowLayoutPanel pAuto;
  LearningSetupForm automaticFlow;
  Control IllustratedItem(string kind,string title,string detail){
   var row=(TableLayoutPanel)Item(1,title,detail);
   row.ColumnStyles[0].Width=76;row.Controls.Remove(row.GetControlFromPosition(0,0));
   row.Controls.Add(new SetupArt(kind,64,58),0,0);return row;
  }
  void BuildAutomatic(){
   pAuto=Page("Set up a new DVR","Automatic connection",3);pages[pAuto].Back=pConnect;
   var refresh=new Button{Text="Refresh network connections",AutoSize=true};
   refresh.Click+=(s,e)=>RefreshEthernet();((FlowLayoutPanel)adapterRow).Controls.Add(refresh);
  }
  public void UseLegacyInstaller(){SetInstallMethod(true);}
  void SetInstallMethod(bool legacy){
#if FACTORY_TEST
   legacy=true;
#endif
   legacyInstall=legacy;
   remoteRequirement.Visible=legacy||WifiFlow;legacySwitch.Visible=!legacy;legacyPower.Visible=true;connectArt.Visible=!legacy&&!WifiFlow;
   remoteRequirement.Controls[1].Controls[1].Text=WifiFlow?"Use it to open the DVR's network settings on the TV.":"You'll press a few buttons to put the DVR into setup mode.";
   noEthernet.Visible=!legacy;wifiSettingsStep.Visible=wifiSettings.Visible=wifiReconnect.Visible=WifiFlow;
   ((TableLayoutPanel)networkRequirement).GetControlFromPosition(1,0).Controls[1].Text=WifiFlow?"To connect the DVR to your household router. Keep this PC on that router's Wi-Fi.":"To plug the DVR straight into this computer for a little while.";
   connectPowerOff.Controls[1].Controls[1].Text=WifiFlow?"Connect HDMI to a TV or monitor so you can change the DVR's network settings with its remote. The aerial can wait.":"If you have a TV or monitor nearby, connect the HDMI, you can leave the aerial out for now.";
   cableInstruction.Controls[1].Controls[0].Text=WifiFlow?"Disconnect any Ethernet cable from the DVR":"Plug the network cable from the DVR into this computer";
   cableInstruction.Controls[1].Controls[1].Text=legacy?"Straight in works best. You'll move it to the router at the end. If this computer only has Wi-Fi, plug the DVR into the router this computer's Wi-Fi uses instead.":"Connect it directly to this computer's Ethernet port, as shown below.";
   if(WifiFlow)cableInstruction.Controls[1].Controls[1].Text="Keep it disconnected while opening the DVR's network settings. The TV and remote are needed for this step.";
   // One selector is shared by both methods; move it instead of duplicating it.
   adapterRow.Parent.Controls.Remove(adapterRow);
   if(legacy){legacyNetworkPanel.Controls.Add(adapterRow);legacyNetworkPanel.Controls.SetChildIndex(adapterRow,5);}else Add(pConnect,adapterRow);
   legacyPower.Controls[1].Controls[0].Text=legacy?"Turn the DVR back on":"Turn on the DVR";
   legacyPower.Controls[1].Controls[1].Text=legacy?"Wait until the TV shows the DVR's normal welcome screen, then press Next.":"Leave the USB stick out. Wait a few seconds for the cable connection, then select the Ethernet port below and press I'm Ready.";
   if(WifiFlow){legacyPower.Controls[1].Controls[0].Text="Power on the DVR and wait for it to start up";legacyPower.Controls[1].Controls[1].Text="Open Configure Network on the TV. If it is unavailable, disconnect the router's internet cable temporarily, leaving the router powered on and this PC connected to its Wi-Fi.";}
   if(WifiFlow){foreach(EthernetAdapter adapter in ethernetAdapters.Items)if(adapter.Wireless&&adapter.Up){ethernetAdapters.SelectedItem=adapter;break;}}
   else if(!legacy&&ethernetAdapters.SelectedItem is EthernetAdapter&&((EthernetAdapter)ethernetAdapters.SelectedItem).Wireless){foreach(EthernetAdapter adapter in ethernetAdapters.Items)if(!adapter.Wireless){ethernetAdapters.SelectedItem=adapter;break;}}
   UpdateWifiSettings();
   pages[pConnect].NextLabel=legacy?"Next":"I'm Ready";
   ApplyView();UpdateNav();
  }
  void UpdateWifiSettings(){
   if(!WifiFlow)return;
   try{if(wifiPlan==null||Learning.AddressPlan.Conflicts(wifiPlan.Pc))wifiPlan=Learning.AddressPlan.Choose();wifiSettings.Text=LearningSetupForm.NetworkSettings(wifiPlan.Dvr.ToString(),wifiPlan.Mask,wifiPlan.Pc.ToString());}
   catch(Exception error){wifiPlan=null;wifiSettings.Text=error.Message;}
  }
  async void BeginAutomatic(){
   if(automaticActive)return;
   var adapter=ethernetAdapters.SelectedItem as EthernetAdapter;
   if(adapter==null||adapter.Wireless!=WifiFlow||WifiFlow&&!adapter.Up){Status(WifiFlow?"Select the connected Wi-Fi network that shares the DVR's router.":"Select the Ethernet port directly connected to the DVR.");return;}
   if(WifiFlow&&wifiPlan==null){Status("Refresh the network connections to choose available setup addresses.");return;}
   if(recoveryLink!=null||utilityFactory!=null){Status("Release the existing recovery or utility connection before starting setup.");return;}
   if(automaticFlow!=null){automaticFlow.Dispose();automaticFlow=null;}
   automaticFlow=new LearningSetupForm(demo,WifiFlow);automaticFlow.Embed(bundle.Text);
   automaticFlow.EmbeddedCompleted+=()=>{automaticActive=false;busy=false;cancel.Enabled=false;advView.Enabled=true;Go(pDone);ApplyView();Status("Installation complete.");};
   automaticFlow.EmbeddedStopped+=()=>{automaticActive=false;busy=false;cancel.Enabled=false;advView.Enabled=true;Go(pConnect);ApplyView();Status("Connection stopped. You can try again when ready.");};
   pAuto.Controls.Clear();pAuto.Controls.Add(automaticFlow);automaticFlow.Show();
   automaticActive=true;busy=true;cancel.Enabled=true;advView.Enabled=true;UpdateNav();ApplyView();Status("Preparing the connection...");
   await automaticFlow.BeginEmbedded(adapter,WifiFlow?wifiPlan:null);
   if(automaticActive){Go(pAuto);Status("Connection ready.");}
  }
  void ShowAutomaticPreview(){
   automaticFlow=new LearningSetupForm(true);automaticFlow.Embed(bundle.Text);pAuto.Controls.Add(automaticFlow);automaticFlow.Show();automaticFlow.PreviewEmbedded();Go(pAuto);
  }
 }
 public sealed partial class LearningSetupForm {
  bool embedded,embeddedPaused,embeddedClosing;
  string embeddedStage="Waiting for the DVR to connect";
  SetupArt setupArt;
  public event Action EmbeddedCompleted,EmbeddedStopped;
  public void Embed(string verifiedPayload){
   embedded=true;payload=verifiedPayload;TopLevel=false;FormBorderStyle=FormBorderStyle.None;
   MinimumSize=Size.Empty;Size=new Size(820,450);content.Padding=new Padding(0,0,0,48);AutoScroll=false;
   title.Font=new Font("Segoe UI Semibold",19);title.MaximumSize=intro.MaximumSize=status.MaximumSize=new Size(760,0);
   setupArt=new SetupArt("power",760,155);content.Controls.Add(setupArt);content.Controls.SetChildIndex(setupArt,3);
   SetPage(1);LayoutEmbedded();
  }
  void LayoutEmbedded(){
   foreach(Control c in content.Controls)c.Visible=c.Name==PageSpacing.SpacerName;
   stop.Visible=false; // The shared wizard footer owns the only Stop button.
   title.Visible=intro.Visible=status.Visible=progress.Visible=true;setupArt.Visible=page==5;
   title.Text=page==5?"Phoenix is installed":page==4?"Installing Phoenix":"Connecting to your DVR";
   intro.Text=page==4?"Keep the DVR powered on and leave the USB stick in place.":manualNetwork?"Keep this PC on Wi-Fi and the DVR connected to the same router by Ethernet.":"Keep the Ethernet cable connected. We'll take care of the setup.";
   if(page==4&&(embeddedStage=="Waiting for the DVR to connect"||embeddedStage=="Found the DVR, checking existing setup"))embeddedStage="Configuring to install Phoenix";
   setupArt.Kind=page==5?"done":page==2?"dvr-usb":page==4?"install":"power";setupArt.Invalidate();
   if(page==2){title.Text="Your DVR is connected";intro.Text="Insert the prepared USB stick into the rear USB port of the DVR.";}
   if(embeddedPaused){action.Visible=true;action.Text="I've inserted the USB stick";action.Enabled=true;action.Parent.Visible=true;}
   // Parent wizard provides the Stop control; keep logs available for recovery.
   logs.Parent.Visible=true;logs.Visible=true;progress.Visible=page!=5;
  }
  public void ShowEmbeddedLog(bool show){if(embedded)logPanel.Visible=show;}
  public void PreviewEmbedded(){SetPage(1);progress.Visible=true;EmbeddedStage("Waiting for the DVR to connect");}
  public async Task BeginEmbedded(EthernetAdapter adapter,Learning.AddressPlan manualPlan=null){
   if(preview){PreviewEmbedded();return;}
   bool failed=false;
   try{
    if(adapter.Wireless&&!manualNetwork)throw new System.IO.IOException("Wi-Fi setup requires manual DVR network settings; DHCP is only available on a direct Ethernet cable.");
    var chosen=Learning.Adapter.List(manualNetwork).FirstOrDefault(a=>a.Id==adapter.Id);
    if(chosen==null)throw new System.IO.IOException("The selected Ethernet port is unavailable.");
    ports.Items.Clear();ports.Items.Add(chosen);ports.SelectedIndex=0;plan=manualPlan??Learning.AddressPlan.Choose();
    await StartDiscovery();LayoutEmbedded();
    if(server==null)throw new System.IO.IOException("Network setup could not start. Check the technical log, then try again.");
   }catch(Exception error){Status(error.Message);failed=true;}
   if(failed)await StopEmbeddedCore();
  }
  void EmbeddedStage(string text){Ui(()=>{embeddedStage=text;status.Text=text;if(setupArt!=null&&page!=2)setupArt.Kind=text.StartsWith("Found")?"checking":text.StartsWith("Rebooting")?"reboot":text.StartsWith("Configuring")||text.StartsWith("Installing")?"install":"power";});}
  void SetEmbeddedStatus(string text){
   if(page==1){if(server!=null&&server.PageCount>0&&embeddedStage=="Waiting for the DVR to connect")embeddedStage="Found the DVR, checking existing setup";status.Text=embeddedStage;}
   else if(page==2)status.Text=embeddedPaused?"Insert the USB stick when ready.":"Configuring to install Phoenix";
   else if(page==4){
    // Keep file details in the session log; count-only messages are safe for the screen.
    if(text.IndexOf("file ",StringComparison.OrdinalIgnoreCase)>=0&&text.IndexOf(" of ",StringComparison.OrdinalIgnoreCase)>=0)status.Text=text;
    else if(text.IndexOf("reboot",StringComparison.OrdinalIgnoreCase)>=0||text.IndexOf("Restarting the DVR",StringComparison.OrdinalIgnoreCase)>=0)EmbeddedStage("Rebooting into installation environment");

    else status.Text=embeddedStage;
   }else status.Text=text;
  }
  void ContinueEmbedded(){
   if(embeddedClosing)return;embeddedPaused=true;LayoutEmbedded();
   action.Text="I've inserted the USB stick";action.Visible=true;action.Parent.Visible=true;
  }
  public async void StopEmbedded(){
   if(!embedded||embeddedClosing)return;await StopEmbeddedCore();
  }
  async Task StopEmbeddedCore(){
   embeddedClosing=true;embeddedPaused=false;
   if(cancel!=null)cancel.Cancel();
   while(busy||probing)await Task.Delay(100);
   timer.Stop();if(link!=null){link.Dispose();link=null;}
   try{await Task.Run((Action)StopDiscovery);}catch(Exception error){Log("Connection cleanup failed: "+error.Message);embeddedClosing=false;status.Text="Connection cleanup needs attention. Open Logs, then try Stop again.";return;}
   if(EmbeddedStopped!=null)EmbeddedStopped();
  }
  public bool CloseEmbedded(){
   if(!embedded||embeddedClosing&&server==null&&!busy&&!probing)return true;
   if(server==null&&!busy&&!probing)return true;
   if(!embeddedClosing)StopEmbedded();
   return false;
  }
 }
}
