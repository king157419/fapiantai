import React from 'react';
import {Composition} from 'remotion';
import {Explainer} from './Explainer';
import {Edit} from './Edit';
import {Demo} from './Demo';

const meta = ({props}) => ({durationInFrames: props.durationInFrames || 300, fps: props.fps || 30});
const metaWH = ({props}) => ({durationInFrames: props.durationInFrames || 300, fps: props.fps || 30, width: props.width || 1920, height: props.height || 1080});

export const RemotionRoot = () => (
  <>
    <Composition id="Edit" component={Edit} width={1080} height={1920} fps={30} durationInFrames={300} defaultProps={{}} calculateMetadata={meta} />
    <Composition id="Explainer" component={Explainer} width={1080} height={1920} fps={30} durationInFrames={300} defaultProps={{}} calculateMetadata={meta} />
    <Composition id="Demo" component={Demo} width={1920} height={1080} fps={30} durationInFrames={300} defaultProps={{}} calculateMetadata={metaWH} />
  </>
);
