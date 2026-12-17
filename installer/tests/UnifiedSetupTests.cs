using System;
using System.Linq;
using System.Reflection;
using System.Windows.Forms;
namespace PhoenixSetup {
 static class UnifiedSetupTests {
  static object Field(object obj,string name){return obj.GetType().GetField(name,BindingFlags.Instance|BindingFlags.NonPublic).GetValue(obj);}
  static void Call(object obj,string name,params object[] args){obj.GetType().GetMethod(name,BindingFlags.Instance|BindingFlags.NonPublic).Invoke(obj,args);}
  static System.Collections.Generic.IEnumerable<Control> All(Control parent){foreach(Control c in parent.Controls){yield return c;foreach(var child in All(c))yield return child;}}
  public static void Run(Action<string,Action> test,Action<bool> assert){
   test("Unified setup defaults to automatic and retains updater and legacy opt-in",()=>{
    using(var f=new MainForm(true)){
     f.Show();f.Preview("ready");Application.DoEvents();
     assert(!(bool)Field(f,"legacyInstall"));
     assert(!((Control)Field(f,"remoteRequirement")).Visible);
     assert(All(f).Any(c=>c.Text=="I've got everything"&&c.Visible));
     assert(All(f).Any(c=>c.Text=="Use Legacy Installer"&&c.Visible));
     assert(f.HasUtilityActions);
     f.Preview("home");assert(All(f).Any(c=>c.Text=="Update my DVR"));
     f.Close();
    }
   });
   test("Unified connect asks for power before readiness and starts no early services",()=>{
    using(var f=new MainForm(true)){
     f.Show();f.Preview("connect");Application.DoEvents();
     var page=(Control)Field(f,"pConnect");var adapter=(Control)Field(f,"adapterRow");
     assert(adapter.Parent==page&&adapter.Visible);
     assert(((Control)Field(f,"legacyPower")).Visible);
     assert(All(f).Any(c=>c.Text=="Turn on the DVR"&&c.Visible));
     assert(All(f).Any(c=>c.Text=="I'm Ready"&&c.Visible));
     assert(Field(f,"automaticFlow")==null);
     f.UseLegacyInstaller();f.Preview("ready");
     assert(((Control)Field(f,"remoteRequirement")).Visible);
     f.Preview("find");assert(All(f).Any(c=>c.Text=="Put the DVR into setup mode"&&c.Visible));
     assert(adapter.Parent!=page);f.Close();
    }
   });
   test("USB confirmation retains only the footer Stop button",()=>{
    using(var f=new MainForm(true)){
     f.Show();f.Preview("automatic");var flow=(LearningSetupForm)Field(f,"automaticFlow");
     flow.SetPage(2);Call(flow,"ContinueEmbedded");((Button)Field(f,"cancel")).Enabled=true;
     Application.DoEvents();assert(!((Control)Field(flow,"stop")).Visible);
     assert(All(f).Count(c=>c is Button&&c.Visible&&c.Text=="Stop")==1);
     f.Close();
    }
   });
   test("Automatic stop finishes cleanup before returning navigation and is idempotent",()=>{
    using(var f=new LearningSetupForm(true)){
     f.Embed("unused");int stopped=0;f.EmbeddedStopped+=()=>stopped++;
     f.StopEmbedded();f.StopEmbedded();var until=DateTime.UtcNow.AddSeconds(3);
     while(stopped==0&&DateTime.UtcNow<until){Application.DoEvents();System.Threading.Thread.Sleep(10);}
     assert(stopped==1&&f.CloseEmbedded());
    }
   });
   test("Automatic installation hides file details and maps reboot milestone",()=>{
    using(var f=new LearningSetupForm(true)){
     f.Embed("unused");f.PreviewEmbedded();
     assert(Field(f,"server")==null&&Field(f,"dhcp")==null);
     f.SetPage(4);Call(f,"SetEmbeddedStatus","Saving a/path/filename");
     var status=(Label)Field(f,"status");assert(status.Text=="Configuring to install Phoenix");
     Call(f,"SetEmbeddedStatus","Verifying file 3 of 12");assert(status.Text=="Verifying file 3 of 12");
     Call(f,"SetEmbeddedStatus","USB verified. Restarting the DVR into setup environment");assert(status.Text=="Rebooting into installation environment");
     assert(f.CloseEmbedded());
    }
   });
  }
 }
}
