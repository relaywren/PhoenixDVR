using System;
using System.IO;

namespace PhoenixSetup {
 public static class LearningRelease {
  public const string Version="2026.12.31-build71";
  public const string PayloadSha="ec4f937e459d888eb4a0c9281a5a1b909a0f433510d22091bc8fdd65d9334dd9";
  public const string CleanBootSha="7b6555c405761b2dda6d1f3d34cf812f886b8c96a6832a05736aa4d78428ae67";
  public static void RequireReviewedPayload(string payload){
   if(Json.Sha(Path.Combine(payload,"payload.json"))!=PayloadSha)throw new IOException("This installer requires its matching USB payload. Extract the complete installer ZIP.");
   var manifest=Usb.Validate(payload);if(manifest.ProtocolVersion!=7)throw new IOException("The supported installer protocol is required.");
   if(Json.Sha(Path.Combine(payload,"phoenix","clean-boot-package.tar.gz"))!=CleanBootSha)throw new IOException("The DVR package is not the reviewed companion package.");
  }
 }
}
