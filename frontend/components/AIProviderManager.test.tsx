// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';

import React from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  createAIProvider,
  discoverAIProviderModels,
  getAIProviders,
  updateAIProvider,
} from '../services/api';
import AIProviderManager from './AIProviderManager';

vi.mock('../services/api', () => ({
  createAIProvider: vi.fn(),
  discoverAIProviderModels: vi.fn(),
  deleteAIProvider: vi.fn(),
  getAIProviders: vi.fn(),
  refreshAIProviderModels: vi.fn(),
  testAIProvider: vi.fn(),
  updateAIProvider: vi.fn(),
}));

const presets = {
  deepseek: {
    label: 'DeepSeek',
    provider_type: 'openai_compatible' as const,
    base_url: 'https://provider.example.test/v1',
    default_model: 'preset-model',
  },
};

afterEach(cleanup);

describe('AIProviderManager model discovery', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getAIProviders).mockResolvedValue({ providers: [], presets });
    vi.mocked(discoverAIProviderModels).mockResolvedValue({ models: ['model-a', 'model-b'] });
    vi.mocked(createAIProvider).mockResolvedValue({} as never);
  });

  it('fills the selector from discovery and saves the selected model with its cache', async () => {
    render(<AIProviderManager />);
    fireEvent.click(await screen.findByRole('button', { name: '添加平台' }));

    fireEvent.change(screen.getByLabelText('API Key'), { target: { value: 'sk-test' } });
    fireEvent.click(screen.getByRole('button', { name: /获取模型/ }));

    await waitFor(() => expect(discoverAIProviderModels).toHaveBeenCalledWith(expect.objectContaining({
      provider_type: 'openai_compatible',
      base_url: 'https://provider.example.test/v1',
      api_key: 'sk-test',
    })));
    expect(screen.getByRole('button', { name: /model-a/ })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /model-a/ }));
    fireEvent.click(screen.getByRole('option', { name: 'model-b' }));
    expect(screen.getByRole('button', { name: /model-b/ })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /保存平台/ }));
    await waitFor(() => expect(createAIProvider).toHaveBeenCalledWith(expect.objectContaining({
      default_model: 'model-b',
      models: ['model-a', 'model-b'],
    })));
  });

  it('restores the cached model list while editing an existing provider', async () => {
    vi.mocked(getAIProviders).mockResolvedValue({
      presets,
      providers: [{
        id: 7,
        name: 'Saved provider',
        provider_type: 'openai_compatible',
        preset: 'deepseek',
        base_url: 'https://provider.example.test/v1',
        default_model: 'cached-model',
        vision_model: '',
        models: ['cached-model', 'second-model'],
        models_cached_at: 123,
        models_cache_fresh: true,
        verification_status: 'verified',
        verification_message: '',
        last_verified_at: 123,
        is_default: false,
        api_key_configured: true,
        api_key_masked: '****test',
      }],
    });

    render(<AIProviderManager />);
    fireEvent.click(await screen.findByRole('button', { name: '编辑平台' }));
    expect(screen.getByRole('button', { name: /cached-model/ })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /cached-model/ }));
    expect(screen.getByRole('option', { name: 'second-model' })).toBeInTheDocument();
  });
});

const VISION_MODEL = 'deepseek-v4-flash-vision-exp';

const savedProvider = (visionModel: string) => ({
  id: 7,
  name: 'Saved provider',
  provider_type: 'openai_compatible' as const,
  preset: 'deepseek',
  base_url: 'https://provider.example.test/v1',
  default_model: 'cached-model',
  vision_model: visionModel,
  models: ['cached-model'],
  models_cached_at: 123,
  models_cache_fresh: true,
  verification_status: 'verified' as const,
  verification_message: '',
  last_verified_at: 123,
  is_default: false,
  api_key_configured: true,
  api_key_masked: '****test',
});

describe('AIProviderManager vision model', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getAIProviders).mockResolvedValue({ providers: [], presets });
    vi.mocked(createAIProvider).mockResolvedValue({} as never);
    vi.mocked(updateAIProvider).mockResolvedValue({} as never);
  });

  it('shows the configured vision model in the list row and in the edit form', async () => {
    vi.mocked(getAIProviders).mockResolvedValue({
      presets,
      providers: [savedProvider(VISION_MODEL)],
    });

    render(<AIProviderManager />);

    expect(await screen.findByText(new RegExp(`视觉：${VISION_MODEL}`))).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '编辑平台' }));
    expect(screen.getByLabelText('视觉模型')).toHaveValue(VISION_MODEL);
  });

  it('marks a provider without a vision model as not enabled', async () => {
    vi.mocked(getAIProviders).mockResolvedValue({
      presets,
      providers: [savedProvider('')],
    });

    render(<AIProviderManager />);

    expect(await screen.findByText(/视觉：未开/)).toBeInTheDocument();
  });

  it('sends the vision model when saving an existing provider', async () => {
    vi.mocked(getAIProviders).mockResolvedValue({
      presets,
      providers: [savedProvider('')],
    });

    render(<AIProviderManager />);
    fireEvent.click(await screen.findByRole('button', { name: '编辑平台' }));
    fireEvent.change(screen.getByLabelText('视觉模型'), { target: { value: `  ${VISION_MODEL}  ` } });
    fireEvent.click(screen.getByRole('button', { name: /保存平台/ }));

    await waitFor(() => expect(updateAIProvider).toHaveBeenCalledWith(
      7,
      expect.objectContaining({ vision_model: VISION_MODEL }),
    ));
  });

  it('leaves the vision model empty when it is not filled in', async () => {
    render(<AIProviderManager />);
    fireEvent.click(await screen.findByRole('button', { name: '添加平台' }));
    fireEvent.change(screen.getByLabelText('API Key'), { target: { value: 'sk-test' } });
    fireEvent.click(screen.getByRole('button', { name: /保存平台/ }));

    await waitFor(() => expect(createAIProvider).toHaveBeenCalledWith(
      expect.objectContaining({ vision_model: '' }),
    ));
  });

  it('keeps an already typed vision model when the preset is switched', async () => {
    vi.mocked(getAIProviders).mockResolvedValue({
      presets: {
        ...presets,
        openai: {
          label: 'OpenAI',
          provider_type: 'openai_compatible' as const,
          base_url: 'https://api.openai.test/v1',
          default_model: 'gpt-preset',
        },
      },
      providers: [],
    });

    render(<AIProviderManager />);
    fireEvent.click(await screen.findByRole('button', { name: '添加平台' }));
    fireEvent.change(screen.getByLabelText('视觉模型'), { target: { value: VISION_MODEL } });
    fireEvent.change(screen.getByLabelText('平台预设'), { target: { value: 'openai' } });

    expect(screen.getByLabelText('视觉模型')).toHaveValue(VISION_MODEL);
    expect(screen.getByLabelText('API 地址')).toHaveValue('https://api.openai.test/v1');
  });
});
