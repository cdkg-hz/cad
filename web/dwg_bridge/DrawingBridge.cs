using System;
using System.IO;
using ACadSharp;
using ACadSharp.IO;

// Separate process keeps DWG conversion failures outside the shop web server.
internal static class DrawingBridge
{
    private static int Main(string[] args)
    {
        if (args.Length != 2) return 2;
        try
        {
#if NET
            System.Text.Encoding.RegisterProvider(System.Text.CodePagesEncodingProvider.Instance);
#endif
            CadDocument source;
            using (var reader = new DxfReader(args[0])) source = reader.Read();
            if (source.Entities.Count == 0) throw new InvalidDataException("Empty source drawing");
            source.Header.CurrentDimensionStyleName = "Standard";
            source.Header.CurrentTextStyleName = "Standard";
            source.Header.CurrentLayerName = "0";
            source.Header.CurrentLineTypeName = "ByLayer";
            source.Header.Version = ACadVersion.AC1015;
            using (var writer = new DwgWriter(args[1], source)) writer.Write();
            using (var reader = new DwgReader(args[1]))
            {
                var restored = reader.Read();
                if (restored.Header.Version != ACadVersion.AC1015 ||
                    restored.Entities.Count != source.Entities.Count ||
                    restored.Header.InsUnits != source.Header.InsUnits)
                    throw new InvalidDataException("DWG modelspace or units changed");
            }
            return 0;
        }
        catch (Exception error)
        {
            Console.Error.WriteLine(error.ToString());
            return 1;
        }
    }
}
