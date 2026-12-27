using System;
using System.Collections;
using SuperheroSwing.Runtime;
using UnityEngine;

/// <summary>Swings from roof to roof through the same rope calls a player's tap makes.</summary>
public sealed class SkylineCeoBot : GameplayBot
{
    private const float NearestSwing = 2.5f;
    private const float LongestHold = 5f;

    // The CEO of each clip in turn, such as "man,woman".
    private readonly string[] cast = Argument("-botCharacters", nameof(CeoCharacter.Man)).Split(',');
    private SwingGameplayController controller;
    private int level;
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

    protected override bool RunEnded => controller.Session.CurrentState != RunState.Playing;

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

    private void FixedUpdate()
    {
        if (controller == null || controller.Character == null || controller.Character.Hand == null || RunEnded)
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
