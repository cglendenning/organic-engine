using System;
using System.Collections;
using SuperheroSwing.Runtime;
using UnityEngine;

/// <summary>
/// Swings from roof to roof through the same rope calls a player's tap makes. Every clip ends on the game's
/// picture of the CEO closing that level, and some open on the CEO standing on the menu.
/// </summary>
public sealed class SkylineCeoBot : GameplayBot
{
    private const float NearestSwing = 2.5f;
    private const float LongestHold = 5f;
    private const float OpeningSeconds = 2.6f;
    private const float OpeningFade = 0.3f;
    private const float OpeningZoom = 1.75f;
    private const float LevelClosedAt = 7.4f;
    private const float PoseAt = 8.1f;
    private const float PoseEntrance = 0.35f;
    private const float PoseZoom = 0.05f;
    private const int CardWidth = 576;
    private const int CardHeight = 800;
    private const int CardCorner = 40;

    // The menu's landscape, back to front, with how far below the horizon line each painting ends.
    private const float SceneryHeight = 768f;
    private const float SceneryHorizon = 570f;
    private const float SceneryLeft = 240f;
    private const float CloudSpeed = 24f;
    private static readonly (string name, float below)[] Scenery =
    {
        ("Clouds", -210f), ("Mountains", 40f), ("Ridges", 60f), ("Hills", 100f), ("Meadow", 250f)
    };

    // The CEO of each clip in turn, such as "man,woman".
    private readonly string[] cast = Argument("-botCharacters", nameof(CeoCharacter.Man)).Split(',');

    // Which clips open on the CEO, such as "1,0,1".
    private readonly string[] openings = Argument("-botOpenings", "0").Split(',');
    private SwingGameplayController controller;
    private int level;
    private Texture2D card;
    private float releaseLead;
    private float attachedAt;
    private float reattachAt;

    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.SubsystemRegistration)]
    private static void ForgetSavedGame()
    {
        if (Requested)
            PlayerPrefs.DeleteAll();
    }

    [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
    private static void Install()
    {
        if (Requested)
            Launch<SkylineCeoBot>();
    }

    protected override string Label => "Level " + level;

    private bool Playing => controller.Session.CurrentState == RunState.Playing;

    private CeoCharacter Ceo => controller.Session.State.SelectedCeo;

    private bool LevelClosed => controller.Session.CurrentState == RunState.Completed && SecondsFilmed >= LevelClosedAt;

    protected override bool RunEnded => !Playing && !LevelClosed;

    protected override IEnumerator BeginRun()
    {
        while (controller == null || controller.Session == null || controller.Character.Head == null)
        {
            controller = FindFirstObjectByType<SwingGameplayController>();
            yield return null;
        }
        foreach (var menu in FindObjectsByType<LegacyFrontEndHud>(FindObjectsSortMode.None))
            Destroy(menu);

        level = Dice.Next(1, SwingGameRules.LevelCount + 1);
        controller.Session.State.maxLevelNumber = SwingGameRules.FreeStyleLevel;
        controller.Session.State.SelectedCeo = (CeoCharacter)Enum.Parse(typeof(CeoCharacter), cast[ClipIndex % cast.Length], true);
        reattachAt = 0f;
        if (!controller.StartLevel(level))
        {
            Fail("level " + level + " did not start");
            yield break;
        }
        yield return new WaitForSeconds(0.5f + (float)Dice.NextDouble() * 5f);
    }

    private void Update()
    {
        // The game celebrates a finished level by itself. The distance is skipped, as in any trailer.
        if (controller != null && controller.Session != null && Playing && SecondsFilmed >= LevelClosedAt)
            controller.Session.RecordForwardProgress(SwingGameRules.GetCompletionDistance(level));
    }

    protected override void DrawOver(Rect picture)
    {
        if (openings[ClipIndex % openings.Length] == "1" && SecondsFilmed < OpeningSeconds)
            DrawOpening(picture, Mathf.Clamp01((OpeningSeconds - SecondsFilmed) / OpeningFade));
        if (LevelClosed && SecondsFilmed >= PoseAt)
            DrawPose(picture, SecondsFilmed - PoseAt);
    }

    /// <summary>The CEO standing on the menu, from head to toe and then closer.</summary>
    private void DrawOpening(Rect picture, float alpha)
    {
        Draw(picture, LandscapeBackdrop.LoadPainting("Sky", TimeOfDay.Sunrise), new Rect(0f, 0f, 1f, 1f), alpha);
        var scale = picture.height / SceneryHeight;
        foreach (var (name, below) in Scenery)
        {
            var painting = LandscapeBackdrop.LoadPainting(name, TimeOfDay.Sunrise);
            var left = SceneryLeft + (name == "Clouds" ? SecondsFilmed * CloudSpeed : 0f);
            Draw(new Rect(0f, (SceneryHorizon + below - painting.height) * scale, picture.width, painting.height * scale),
                painting, new Rect(left / painting.width, 0f, picture.width / (scale * painting.width), 1f), alpha);
        }

        var portrait = CeoRig.Portrait(Ceo);
        var zoom = Mathf.Lerp(1f, OpeningZoom, Mathf.SmoothStep(0f, 1f, (SecondsFilmed - 0.5f) / (OpeningSeconds - 0.5f)));
        var height = picture.height * 0.96f * zoom;
        var width = height * portrait.width / portrait.height;
        Draw(new Rect(picture.center.x - width * 0.5f, picture.height * 0.03f, width, height),
            portrait, new Rect(0f, 0f, 1f, 1f), alpha);
    }

    /// <summary>The card of the result screen, with the pose the game shows for this CEO and level.</summary>
    private void DrawPose(Rect picture, float seconds)
    {
        var pose = CeoPoses.Picture(Ceo, level, true);
        var entrance = Mathf.SmoothStep(0f, 1f, seconds / PoseEntrance);
        var height = picture.height * 0.9f * (1f + PoseZoom * seconds / (PoseEntrance * 10f));
        var area = new Rect(0f, 0f, height * CardWidth / CardHeight, height);
        area.center = new Vector2(picture.center.x, Mathf.Lerp(picture.height * 1.5f, picture.center.y, entrance));
        card = card != null ? card : MakeCard();
        Draw(area, card, new Rect(0f, 0f, 1f, 1f), 0.94f);
        var width = area.width * 0.9f;
        var tall = Mathf.Min(width * pose.height / pose.width, area.height * 0.98f);
        width = tall * pose.width / pose.height;
        Draw(new Rect(area.center.x - width * 0.5f, area.yMax - tall, width, tall), pose, new Rect(0f, 0f, 1f, 1f), 1f);
    }

    /// <summary>A white card with smooth round corners.</summary>
    private static Texture2D MakeCard()
    {
        var made = new Texture2D(CardWidth, CardHeight, TextureFormat.RGBA32, false) { wrapMode = TextureWrapMode.Clamp };
        var middle = new Vector2(CardWidth, CardHeight) * 0.5f;
        for (var y = 0; y < CardHeight; y++)
        for (var x = 0; x < CardWidth; x++)
        {
            var past = new Vector2(
                Mathf.Max(0f, Mathf.Abs(x + 0.5f - middle.x) - middle.x + CardCorner),
                Mathf.Max(0f, Mathf.Abs(y + 0.5f - middle.y) - middle.y + CardCorner));
            made.SetPixel(x, y, new Color(1f, 1f, 1f, Mathf.Clamp01(CardCorner + 0.5f - past.magnitude)));
        }
        made.Apply();
        return made;
    }

    private static void Draw(Rect area, Texture picture, Rect part, float alpha)
    {
        // Unity's picture shader doubles colors, so half grey leaves them as they are.
        Graphics.DrawTexture(area, picture, part, 0, 0, 0, 0, new Color(0.5f, 0.5f, 0.5f, 0.5f * alpha));
    }

    private void FixedUpdate()
    {
        if (controller == null || controller.Character == null || controller.Character.Hand == null || !Playing)
            return;
        var rope = controller.Character.Hand.GetComponent<SwingRopeController>();
        var head = controller.Character.Head;
        if (rope == null || head == null)
            return;

        if (rope.IsAttached)
        {
            var past = head.position.x - rope.AnchorPoint.x;
            var swungThrough = past > rope.LockedRopeDistance * releaseLead && head.linearVelocity.x > 0f && head.linearVelocity.y > 0f;
            if (swungThrough || (Time.time - attachedAt > LongestHold && head.linearVelocity.x > 0f && past > 0f))
            {
                rope.Release();
                reattachAt = Time.time + 0.12f + (float)Dice.NextDouble() * 0.2f;
            }
            return;
        }

        if (Time.time < reattachAt)
            return;
        var next = ChooseAnchor(head.position);
        if (next == null || !rope.AttachToAnchor(next))
            return;
        attachedAt = Time.time;
        releaseLead = 0.1f + (float)Dice.NextDouble() * 0.4f;
    }

    /// <summary>The next roof far enough ahead to swing under. Straight overhead would only hang still.</summary>
    private SwingAnchor ChooseAnchor(Vector2 head)
    {
        SwingAnchor next = null;
        foreach (var anchor in controller.LevelRuntime.Anchors)
        {
            if (anchor == null || anchor.Building == null || anchor.WorldPosition.x < head.x + NearestSwing)
                continue;
            if (next == null || anchor.WorldPosition.x < next.WorldPosition.x)
                next = anchor;
        }
        return next;
    }
}
