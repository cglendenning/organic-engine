using System;
using System.Collections;
using System.Collections.Generic;
using MandalaRings.Core;
using MandalaRings.Services;
using UnityEngine;

namespace MandalaRings.Play
{
    /// <summary>
    /// Turns the last rings of a mandala into place with one unhurried finger, up to the bloom. The four times of day
    /// take turns.
    /// </summary>
    [DefaultExecutionOrder(100)]
    public sealed class MandalaRingsBot : GameplayBot
    {
        private const string Prefix = "bot.";
        private const float Frame = 1f / 30f;
        private const int UnseenFramesPerDrawnFrame = 30;
        private const int FewestRings = 4;
        private const int SeamsFilmed = 3;
        private const float DaySettles = 9f;
        private const float LongestWait = 20f;
        private const float PauseSeconds = 0.35f;
        // Below this part of a circle a ring goes the long way round, for a tiny turn is hard to see.
        private const float ShortestTurn = 0.25f;
        private const float QuickestTurn = 1.6f;
        private const float SecondsPerCircle = 1.7f;
        // A player goes a little too far, sees the blossoms fit, and comes back.
        private const float ReachPart = 0.76f;
        private const float LeastTooFar = 0.6f;
        private const float MostTooFar = 1.3f;
        // The words of a Short cover its top and its bottom. In between fits the whole game, from the meditator down to the mandala.
        private const float PictureFrom = 0.13f;
        private const float PictureHeight = 0.8125f;
        private const int EdgeColors = 8;

        private readonly Texture2D[] edges = new Texture2D[2];
        private GameRoot root;
        private Texture2D row;
        private bool filming;
        private int firstTime;
        private float pause;
        private float turned;
        private float turnSeconds;
        private float tooFar;
        private float startAngle;
        private int ring;
        private int steps;

        protected override Vector2Int PictureSize => new Vector2Int(1080, 1920);

        protected override float MovingDifference => 1f;

        protected override string Label => Stages.Time(root.Number) + " " + root.Number;

        protected override bool RunEnded => root.Now != GameRoot.State.Playing && root.Now != GameRoot.State.Harmony;

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.BeforeSceneLoad)]
        private static void KeepRecordsApart()
        {
            if (!Requested)
                return;
            GameRoot.RecordsPrefix = Prefix;
            // Opens every screen.
            new Records(Prefix).Finish(Stages.Last);
        }

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
        private static void Install()
        {
            if (Requested)
                Launch<MandalaRingsBot>();
        }

        protected override IEnumerator BeginRun()
        {
            filming = false;
            if (root == null)
            {
                root = FindAnyObjectByType<GameRoot>();
                root.enabled = false;
                root.GetComponent<FrameRate>().enabled = false;
                root.Camera.tag = "MainCamera";
                root.Camera.rect = new Rect(0f, PictureFrom, 1f, PictureHeight);
                firstTime = Dice.Next(Stages.Last / Stages.PerTime);
                for (var edge = 0; edge < edges.Length; edge++)
                    edges[edge] = new Texture2D(EdgeColors, 1, TextureFormat.RGB24, false) { wrapMode = TextureWrapMode.Clamp };
            }

            var number = ChooseScreen();
            root.Go(number);
            for (var waited = 0f; root.Number != number || root.Now != GameRoot.State.Playing; waited += Frame * UnseenFramesPerDrawnFrame)
            {
                if (waited > LongestWait)
                {
                    Fail("screen " + number + " did not open");
                    yield break;
                }
                StepUnseen();
                yield return null;
            }
            while (root.Puzzle.Seams - root.Puzzle.Linked > SeamsFilmed)
            {
                PlanTurn();
                while (steps != 0)
                    Play();
            }
            // The light of the new time of day comes slowly.
            for (var waited = 0f; waited < DaySettles; waited += Frame * UnseenFramesPerDrawnFrame)
            {
                StepUnseen();
                yield return null;
            }
            PlanTurn();
            filming = true;
        }

        private int ChooseScreen()
        {
            var time = (firstTime + ClipIndex) % (Stages.Last / Stages.PerTime);
            var fitting = new List<int>();
            for (var number = time * Stages.PerTime + 1; number <= (time + 1) * Stages.PerTime; number++)
                if (Stages.Get(number).Rings >= FewestRings)
                    fitting.Add(number);
            return fitting[Dice.Next(fitting.Count)];
        }

        private void StepUnseen()
        {
            for (var i = 0; i < UnseenFramesPerDrawnFrame; i++)
                root.Step(Frame);
        }

        private void Update()
        {
            if (filming)
                Play();
        }

        /// <summary>One frame of the finger and the game.</summary>
        private void Play()
        {
            if (steps != 0)
                MoveFinger();
            else if (root.Now == GameRoot.State.Playing && (pause -= Frame) <= 0f)
                PlanTurn();
            root.Step(Frame);
        }

        /// <summary>Chooses two neighbours that are not linked yet, and which of them is turned to the other.</summary>
        private void PlanTurn()
        {
            var puzzle = root.Puzzle;
            var open = new List<int>();
            for (var seam = 0; seam < puzzle.Seams; seam++)
                if (!puzzle.IsLinked(seam))
                    open.Add(seam);
            var chosen = open[Dice.Next(open.Count)];
            var turnsInner = Dice.Next(2) == 0;
            ring = turnsInner ? chosen : chosen + 1;
            steps = (puzzle.Place(turnsInner ? chosen + 1 : chosen) - puzzle.Place(ring) + puzzle.Steps) % puzzle.Steps;
            if (steps * 2 > puzzle.Steps)
                steps -= puzzle.Steps;
            if (Math.Abs(steps) < puzzle.Steps * ShortestTurn)
                steps -= Math.Sign(steps) * puzzle.Steps;
            turned = 0f;
            turnSeconds = QuickestTurn + SecondsPerCircle * Math.Abs(steps) / puzzle.Steps;
            tooFar = Mathf.Lerp(LeastTooFar, MostTooFar, (float)Dice.NextDouble()) * Math.Sign(steps);
            startAngle = Dice.Next(360);
            root.Mandala.Hold(FingerAt(0f));
        }

        private void MoveFinger()
        {
            turned += Frame / turnSeconds;
            var place = turned < ReachPart
                ? Mathf.SmoothStep(0f, steps + tooFar, turned / ReachPart)
                : Mathf.SmoothStep(steps + tooFar, steps, (turned - ReachPart) / (1f - ReachPart));
            root.Mandala.Drag(FingerAt(place));
            if (turned < 1f)
                return;
            steps = 0;
            pause = PauseSeconds;
            root.Mandala.Release();
        }

        private Vector2 FingerAt(float place)
        {
            var angle = (startAngle + place * 360f / root.Puzzle.Steps) * Mathf.Deg2Rad;
            var far = new MandalaPlan(root.Puzzle.Rings).MiddleOf(ring);
            return root.Mandala.transform.TransformPoint(new Vector3(Mathf.Cos(angle), Mathf.Sin(angle)) * far);
        }

        /// <summary>Lets the sky go on above the game and the water below it, where the words of a Short stand.</summary>
        protected override void DrawOver(Rect picture)
        {
            var bottom = Mathf.RoundToInt(picture.height * PictureFrom);
            var top = Mathf.RoundToInt(picture.height * (PictureFrom + PictureHeight));
            Extend(0, top - 2, new Rect(0f, 0f, picture.width, picture.height - top + 1), picture);
            Extend(1, bottom + 1, new Rect(0f, picture.height - bottom - 1, picture.width, bottom + 1), picture);
        }

        private void Extend(int edge, int fromRow, Rect over, Rect picture)
        {
            row = row != null ? row : new Texture2D((int)picture.width, 1, TextureFormat.RGB24, false);
            row.ReadPixels(new Rect(0, fromRow, row.width, 1), 0, 0, false);
            var seen = row.GetPixels();
            var width = seen.Length / EdgeColors;
            for (var part = 0; part < EdgeColors; part++)
            {
                var sum = Color.clear;
                for (var x = part * width; x < (part + 1) * width; x++)
                    sum += seen[x];
                edges[edge].SetPixel(part, 0, sum / width);
            }
            edges[edge].Apply();
            Graphics.DrawTexture(over, edges[edge]);
        }
    }
}
