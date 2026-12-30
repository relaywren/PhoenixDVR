using System;
using System.IO;

namespace PhoenixSetup {
 public static class LearningRelease {
  public const string Version="2026.12.30-build70";
  public const string PayloadSha="422cd4a56c9681324188f188f0a0e0a0a42a605d17221bd4e00bf8cc745995a7";
  public const string CleanBootSha="76368bf6ac744a4de058b5e8ba97d4c3efe5411df658d8eee441c3ee2074f404";
  public static void RequireReviewedPayload(string payload){
   if(Json.Sha(Path.Combine(payload,"payload.json"))!=PayloadSha)throw new IOException("This installer requires its matching USB payload. Extract the complete installer ZIP.");
   var manifest=Usb.Validate(payload);if(manifest.ProtocolVersion!=7)throw new IOException("The supported installer protocol is required.");
   if(Json.Sha(Path.Combine(payload,"phoenix","clean-boot-package.tar.gz"))!=CleanBootSha)throw new IOException("The DVR package is not the reviewed companion package.");
  }
 }
}
