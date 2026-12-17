using System;
using System.Drawing;
using System.Linq;
using System.Threading.Tasks;
using System.Windows.Forms;
using Learning=PhoenixSetup.Learning;

namespace PhoenixSetup {
 public sealed partial class MainForm {
  bool legacyInstall,automaticActive;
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
   remoteRequirement.Visible=legacy;legacySwitch.Visible=!legacy;legacyPower.Visible=true;connectArt.Visible=!legacy;
   cableInstruction.Controls[1].Controls[1].Text=legacy?"Straight in works best. You'll move it to the router at the end. If this computer only has Wi-Fi, plug the DVR into the router this computer's Wi-Fi uses instead.":"Connect it directly to this computer's Ethernet port, as shown below.";
   // One selector is shared by both methods; move it instead of duplicating it.
   adapterRow.Parent.Controls.Remove(adapterRow);
   if(legacy){legacyNetworkPanel.Controls.Add(adapterRow);legacyNetworkPanel.Controls.SetChildIndex(adapterRow,5);}else Add(pConnect,adapterRow);
   legacyPower.Controls[1].Controls[0].Text=legacy?"Turn the DVR back on":"Turn on the DVR";
   legacyPower.Controls[1].Controls[1].Text=legacy?"Wait until the TV shows the DVR's normal welcome screen, then press Next.":"Leave the USB stick out. Wait a few seconds for the cable connection, then select the Ethernet port below and press I'm Ready.";
   pages[pConnect].NextLabel=legacy?"Next":"I'm Ready";
   ApplyView();UpdateNav();
  }
  async void BeginAutomatic(){
   if(automaticActive)return;
   var adapter=ethernetAdapters.SelectedItem as EthernetAdapter;
   if(adapter==null||adapter.Wireless){Status("Select the Ethernet port directly connected to the DVR.");return;}
   if(recoveryLink!=null||utilityFactory!=null){Status("Release the existing recovery or utility connection before starting setup.");return;}
   if(automaticFlow!=null){automaticFlow.Dispose();automaticFlow=null;}
   automaticFlow=new LearningSetupForm(demo);automaticFlow.Embed(bundle.Text);
   automaticFlow.EmbeddedCompleted+=()=>{automaticActive=false;busy=false;cancel.Enabled=false;advView.Enabled=true;Go(pDone);ApplyView();Status("Installation complete.");};
   automaticFlow.EmbeddedStopped+=()=>{automaticActive=false;busy=false;cancel.Enabled=false;advView.Enabled=true;Go(pConnect);ApplyView();Status("Connection stopped. You can try again when ready.");};
   pAuto.Controls.Clear();pAuto.Controls.Add(automaticFlow);automaticFlow.Show();
   automaticActive=true;busy=true;cancel.Enabled=true;advView.Enabled=true;UpdateNav();ApplyView();Status("Preparing the connection...");
   await automaticFlow.BeginEmbedded(adapter);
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
   MinimumSize=Size.Empty;Size=new Size(820,450);content.Padding=new Padding(0);AutoScroll=false;
   title.Font=new Font("Segoe UI Semibold",19);title.MaximumSize=intro.MaximumSize=status.MaximumSize=new Size(760,0);
   setupArt=new SetupArt("power",760,155);content.Controls.Add(setupArt);content.Controls.SetChildIndex(setupArt,3);
   SetPage(1);LayoutEmbedded();
  }
  void LayoutEmbedded(){
   foreach(Control c in content.Controls)c.Visible=false;
   stop.Visible=false; // The shared wizard footer owns the only Stop button.
   title.Visible=intro.Visible=status.Visible=progress.Visible=true;setupArt.Visible=page==5;
   title.Text=page==5?"Phoenix is installed":page==4?"Installing Phoenix":"Connecting to your DVR";
   intro.Text=page==4?"Keep the DVR powered on and leave the USB stick in place.":"Keep the Ethernet cable connected. We'll take care of the setup.";
   if(page==4&&(embeddedStage=="Waiting for the DVR to connect"||embeddedStage=="Found the DVR, checking existing setup"))embeddedStage="Configuring to install Phoenix";
   setupArt.Kind=page==5?"done":page==2?"dvr-usb":page==4?"install":"power";setupArt.Invalidate();
   if(page==2){title.Text="Your DVR is connected";intro.Text="Insert the prepared USB stick into the rear USB port of the DVR.";}
   if(embeddedPaused){action.Visible=true;action.Text="I've inserted the USB stick";action.Enabled=true;action.Parent.Visible=true;}
   // Parent wizard provides the Stop control; keep logs available for recovery.
   logs.Parent.Visible=true;logs.Visible=true;progress.Visible=page!=5;
  }
  public void ShowEmbeddedLog(bool show){if(embedded)logPanel.Visible=show;}
  public void PreviewEmbedded(){SetPage(1);progress.Visible=true;EmbeddedStage("Waiting for the DVR to connect");}
  public async Task BeginEmbedded(EthernetAdapter adapter){
   if(preview){PreviewEmbedded();return;}
   bool failed=false;
   try{
    var chosen=Learning.Adapter.List().FirstOrDefault(a=>a.Id==adapter.Id);
    if(chosen==null)throw new System.IO.IOException("The selected Ethernet port is unavailable.");
    ports.Items.Clear();ports.Items.Add(chosen);ports.SelectedIndex=0;plan=Learning.AddressPlan.Choose();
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
