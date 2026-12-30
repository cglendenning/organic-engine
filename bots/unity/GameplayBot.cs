using System;
using System.Collections;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using UnityEngine;
using Debug = UnityEngine.Debug;

/// <summary>
/// Plays a game and films it. Injected into a disposable copy of a game by bots/build.py, never into the
/// shipped game. Game time is tied to filmed frames, so the footage is smooth however slowly it renders.
/// </summary>
[DefaultExecutionOrder(32000)]
public abstract class GameplayBot : MonoBehaviour
{
    private const int FramesPerSecond = 30;
    private const int AttemptsPerClip = 8;
    private const int PixelStep = 101;
    private const float MovingShare = 0.8f;

    protected System.Random Dice { get; private set; }

    /// <summary>Which clip of this recording is being filmed, from 0.</summary>
    protected int ClipIndex { get; private set; }

    /// <summary>Seconds of the current clip already on film.</summary>
    protected float SecondsFilmed => (float)framesFilmed / FramesPerSecond;

    private int width;
    private int height;
    private int framesWanted;
    private int framesFilmed;
    private int secondsMoving;
    private byte[] lastSecond;
    private RenderTexture target;
    private Texture2D pixels;
    private Process encoder;

    /// <summary>Starts a new run and returns once it is worth filming.</summary>
    protected abstract IEnumerator BeginRun();

    /// <summary>True when the current run is over and filming must stop.</summary>
    protected abstract bool RunEnded { get; }

    /// <summary>Short name of what is being played, such as "Mission 12". Shown in the video title.</summary>
    protected abstract string Label { get; }

    /// <summary>The size of the film in pixels. A game that fills a phone's whole screen asks for a tall one.</summary>
    protected virtual Vector2Int PictureSize => new Vector2Int(1080, 880);

    /// <summary>How much the picture must change in a second to count as movement. Fine lines on a still scene change little.</summary>
    protected virtual float MovingDifference => 2f;

    /// <summary>Draws over the filmed picture, in pixels from its top left. For screens the camera does not see.</summary>
    protected virtual void DrawOver(Rect picture)
    {
    }

    public static bool Requested => Argument("-botOutput", null) != null;

    public static string Argument(string name, string fallback)
    {
        var arguments = Environment.GetCommandLineArgs();
        var at = Array.IndexOf(arguments, name);
        return at >= 0 && at + 1 < arguments.Length ? arguments[at + 1] : fallback;
    }

    public static int IntArgument(string name, int fallback) =>
        int.Parse(Argument(name, fallback.ToString(CultureInfo.InvariantCulture)), CultureInfo.InvariantCulture);

    protected static void Launch<T>() where T : GameplayBot
    {
        var bot = new GameObject("Gameplay Bot");
        DontDestroyOnLoad(bot);
        bot.AddComponent<T>();
    }

    private void Start()
    {
        Application.logMessageReceived += StopOnOwnError;
        width = IntArgument("-botWidth", PictureSize.x);
        height = IntArgument("-botHeight", PictureSize.y);
        framesWanted = IntArgument("-botSeconds", 13) * FramesPerSecond;
        Dice = new System.Random(IntArgument("-botSeed", 1));
        UnityEngine.Random.InitState(Dice.Next());
        AudioListener.volume = 0f;
        Time.captureFramerate = FramesPerSecond;
        target = new RenderTexture(width, height, 24, RenderTextureFormat.ARGB32) { antiAliasing = 4 };
        pixels = new Texture2D(width, height, TextureFormat.RGB24, false);
        StartCoroutine(RecordAll());
    }

    private IEnumerator RecordAll()
    {
        var output = Argument("-botOutput", null);
        Directory.CreateDirectory(output);
        var clips = IntArgument("-botClips", 1);
        for (var clip = 0; clip < clips; clip++)
        {
            ClipIndex = clip;
            var name = Path.Combine(output, "clip" + clip.ToString("D3"));
            var attempt = 0;
            while (!File.Exists(name + ".txt"))
            {
                if (++attempt > AttemptsPerClip)
                {
                    Fail("no run lasted long enough in " + AttemptsPerClip + " attempts");
                    yield break;
                }
                yield return BeginRun();
                var label = Label;
                StartEncoder(name + ".mp4");
                while (encoder != null && framesFilmed < framesWanted && !RunEnded)
                    yield return null;
                var moving = secondsMoving >= (framesWanted / FramesPerSecond - 1) * MovingShare;
                var complete = framesFilmed >= framesWanted && moving;
                StopEncoder();
                Debug.Log("[BOT] " + label + (complete ? " filmed" : " rejected") + ": " + framesFilmed + " frames, " +
                          secondsMoving + " seconds with movement");
                if (complete)
                    File.WriteAllText(name + ".txt", label);
                else
                    File.Delete(name + ".mp4");
            }
        }
        Debug.Log("[BOT] finished");
        Application.Quit(0);
    }

    /// <summary>After an update the bot may no longer fit the game. Say so at once instead of waiting forever.</summary>
    private void StopOnOwnError(string message, string stackTrace, LogType type)
    {
        if (type == LogType.Exception && stackTrace.Contains(GetType().Name))
            Fail("the bot no longer fits the game: " + message);
    }

    protected static void Fail(string reason)
    {
        Debug.LogError("[BOT] " + reason);
        Application.Quit(1);
    }

    private void StartEncoder(string path)
    {
        framesFilmed = 0;
        secondsMoving = 0;
        lastSecond = null;
        encoder = Process.Start(new ProcessStartInfo
        {
            FileName = Argument("-botFfmpeg", "ffmpeg"),
            Arguments = "-loglevel error -y -f rawvideo -pix_fmt rgb24 -s " + width + "x" + height + " -r " + FramesPerSecond +
                        " -i - -vf vflip -c:v libx264 -preset veryfast -crf 16 -pix_fmt yuv420p \"" + path + "\"",
            RedirectStandardInput = true,
            UseShellExecute = false
        });
    }

    private void StopEncoder()
    {
        encoder.StandardInput.BaseStream.Flush();
        encoder.StandardInput.Close();
        encoder.WaitForExit();
        encoder.Dispose();
        encoder = null;
    }

    private void LateUpdate()
    {
        var view = Camera.main;
        if (view == null)
            return;
        if (view.targetTexture != target)
            view.targetTexture = target;
        if (encoder == null || framesFilmed >= framesWanted)
            return;
        view.Render();
        RenderTexture.active = target;
        GL.PushMatrix();
        GL.LoadPixelMatrix(0f, width, height, 0f);
        DrawOver(new Rect(0f, 0f, width, height));
        GL.PopMatrix();
        pixels.ReadPixels(new Rect(0, 0, width, height), 0, 0, false);
        RenderTexture.active = null;
        var frame = pixels.GetRawTextureData();
        encoder.StandardInput.BaseStream.Write(frame, 0, frame.Length);
        if (framesFilmed++ % FramesPerSecond != 0)
            return;
        if (lastSecond != null && AverageDifference(frame, lastSecond) > MovingDifference)
            secondsMoving++;
        lastSecond = frame;
    }

    private static float AverageDifference(byte[] now, byte[] before)
    {
        long total = 0;
        var samples = 0;
        for (var i = 0; i < now.Length; i += PixelStep, samples++)
            total += Math.Abs(now[i] - before[i]);
        return (float)total / samples;
    }
}
