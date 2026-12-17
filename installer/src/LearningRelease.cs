using System;
using System.IO;

namespace PhoenixSetup {
 public static class LearningRelease {
  public const string Version="2026.12.17-build44";
  public const string PayloadSha="e2fa7544c5ecce5aab8e81a354d57c17634baa3fbb604f99dc34af0004f076e5";
  public const string CleanBootSha="61b9057307490f97e64b0d653ead4bf46f2252d76f73e84009874e47d07eb23c";
  public static void RequireBuild44(string payload){
   if(Json.Sha(Path.Combine(payload,"payload.json"))!=PayloadSha)throw new IOException("This installer requires its original build44 USB payload. Extract the complete installer ZIP.");
   var manifest=Usb.Validate(payload);if(manifest.ProtocolVersion!=7)throw new IOException("The build44 installer protocol is required.");
   if(Json.Sha(Path.Combine(payload,"phoenix","clean-boot-package.tar.gz"))!=CleanBootSha)throw new IOException("The DVR package is not the reviewed build44 package.");
  }
 }
}
