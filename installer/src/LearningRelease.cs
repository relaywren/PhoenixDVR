using System;
using System.IO;

namespace PhoenixSetup {
 public static class LearningRelease {
  public const string Version="2027.01.02-build76";
  public const string PayloadSha="3de81fbced1668f4abdcca42e40a1c846e5f02bee85652e603459ba3e58aae4a";
  public const string CleanBootSha="8b259f0e82f42aa262f9ec777c35f774256d443c8710be7091a63495bc8835ae";
  public static void RequireReviewedPayload(string payload){
   if(Json.Sha(Path.Combine(payload,"payload.json"))!=PayloadSha)throw new IOException("This installer requires its matching USB payload. Extract the complete installer ZIP.");
   var manifest=Usb.Validate(payload);if(manifest.ProtocolVersion!=7)throw new IOException("The supported installer protocol is required.");
   if(Json.Sha(Path.Combine(payload,"phoenix","clean-boot-package.tar.gz"))!=CleanBootSha)throw new IOException("The DVR package is not the reviewed companion package.");
  }
 }
}
