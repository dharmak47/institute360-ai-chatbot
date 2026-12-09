
require('dotenv').config();

const express = require('express');
const cors = require('cors');
const crypto = require('crypto');

const app = express();

const PORT = process.env.PORT || 5000;

const OLLAMA_URL =
  process.env.OLLAMA_URL || 'http://127.0.0.1:11434';

const QDRANT_URL =
  process.env.QDRANT_URL || 'http://127.0.0.1:6333';

const GENERATION_MODEL =
  process.env.MODEL || 'qwen2.5:3b';

const EMBEDDING_MODEL =
  process.env.EMBEDDING_MODEL || 'nomic-embed-text:latest';

const COLLECTION_NAME =
  'institute360_marketing_knowledge';

const VECTOR_SIZE = 768;
const TOP_K = 5;
const MIN_SCORE = 0.30;

app.use(cors());
app.use(express.json({ limit: '1mb' }));

// --------------------------------------------------
// HEALTH CHECK
// --------------------------------------------------

app.get('/api/health', async (req, res) => {
  try {
    const [ollamaResponse, qdrantResponse] = await Promise.all([
      fetch(`${OLLAMA_URL}/api/tags`),
      fetch(`${QDRANT_URL}/collections/${COLLECTION_NAME}`)
    ]);

    const ollamaOK = ollamaResponse.ok;
    const qdrantOK = qdrantResponse.ok;

    res.status(ollamaOK && qdrantOK ? 200 : 503).json({
      status: ollamaOK && qdrantOK ? 'ok' : 'degraded',
      provider: 'ollama',
      model: GENERATION_MODEL,
      embedding_model: EMBEDDING_MODEL,
      qdrant_collection: COLLECTION_NAME,
      ollama: ollamaOK,
      qdrant: qdrantOK
    });

  } catch (error) {
    res.status(503).json({
      status: 'error',
      error: error.message
    });
  }
});

// --------------------------------------------------
// GENERATE QUESTION EMBEDDING
// --------------------------------------------------

async function generateEmbedding(text) {
  const response = await fetch(`${OLLAMA_URL}/api/embed`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json'
    },
    body: JSON.stringify({
      model: EMBEDDING_MODEL,
      input: text
    })
  });

  if (!response.ok) {
    throw new Error('Ollama embedding generation failed.');
  }

  const data = await response.json();
  const vector = data.embeddings?.[0];

  if (!Array.isArray(vector) || vector.length !== VECTOR_SIZE) {
    throw new Error(
      `Invalid embedding dimensions. Expected ${VECTOR_SIZE}.`
    );
  }

  return vector;
}

// --------------------------------------------------
// SEARCH QDRANT
// --------------------------------------------------

async function searchQdrant(vector) {
  const response = await fetch(
    `${QDRANT_URL}/collections/${COLLECTION_NAME}/points/search`,
    {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json'
      },
      body: JSON.stringify({
        vector,
        limit: TOP_K,
        with_payload: true,
        with_vector: false,
        score_threshold: MIN_SCORE
      })
    }
  );

  if (!response.ok) {
    throw new Error('Qdrant document retrieval failed.');
  }

  const data = await response.json();

  return data.result || [];
}

// --------------------------------------------------
// RETRIEVE RELEVANT DOCUMENT CHUNKS
// --------------------------------------------------

async function retrieveRelevantResults(question) {
  console.log('Retrieving:', question);

  const vector = await generateEmbedding(question);
  const results = await searchQdrant(vector);

  return results.filter(
    item =>
      item.score >= MIN_SCORE &&
      typeof item.payload?.text === 'string' &&
      item.payload.text.trim().length > 0
  );
}

// --------------------------------------------------
// BUILD CONTEXT FROM PDF CHUNKS
// --------------------------------------------------

function buildContext(results) {
  return results.map((item, index) => {
    const payload = item.payload;

    return `
SOURCE ${index + 1}
Document: ${payload.file_name || payload.source || 'Unknown'}
Page: ${payload.page ?? 'Unknown'}
Chunk: ${payload.chunk_number ?? 'Unknown'}
Content:
${payload.text}
`;
  }).join('\n\n');
}

// --------------------------------------------------
// DETECT MIXED FEATURES + PRICING QUESTIONS
// --------------------------------------------------

function isMixedFeaturePricingQuestion(question) {
  const asksPricing =
    /\b(price|pricing|subscription|monthly charge|monthly charges|monthly cost|monthly fee|cost|how much)\b/i
      .test(question);

  const asksFeatures =
    /\b(feature|features|functionality|functionalities|capabilities|main functions)\b/i
      .test(question);

  return asksPricing && asksFeatures;
}

// --------------------------------------------------
// CHECK WHETHER PRICING IS EXPLICITLY UNSPECIFIED
// --------------------------------------------------

function pricingIsUnavailable(context) {
  return /(?:not specified|not provided|not stated|not available)[\s\S]{0,300}(?:pricing|subscription|monthly charges|monthly price|monthly fee)/i
    .test(context);
}

// --------------------------------------------------
// GENERATE ANSWER USING RETRIEVED PDF CONTEXT
// --------------------------------------------------

async function generateAnswer(question, context) {
  const systemPrompt = `
You are the official Institute360 marketing assistant.

Answer the user's question using ONLY the supplied
Institute360 marketing knowledge base context.

STRICT RULES:

1. Use the supplied PDF content as your only factual source.

2. Answer the specific question clearly and directly.

3. Do not invent features, prices, services, statistics,
   contact information, or product capabilities.

4. Do not use unsupported general knowledge as if it
   were confirmed Institute360 information.

5. If the supplied context does not contain the requested
   information, clearly state that it is not specified
   in the Institute360 marketing knowledge base.

6. If the context contains the requested information,
   answer using that information.

7. Do not reject an answer when relevant information
   is available in the context.

8. Do not fabricate information.

9. Answer professionally using bullet points when useful.

INSTITUTE360 KNOWLEDGE BASE CONTEXT:

${context}
`;

  const response = await fetch(`${OLLAMA_URL}/api/chat`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json'
    },
    body: JSON.stringify({
      model: GENERATION_MODEL,
      messages: [
        {
          role: 'system',
          content: systemPrompt
        },
        {
          role: 'user',
          content: question
        }
      ],
      stream: false,
      options: {
        temperature: 0.1,
        num_predict: 700
      }
    })
  });

  if (!response.ok) {
    throw new Error('Ollama answer generation failed.');
  }

  const data = await response.json();
  const reply = data.message?.content;

  if (!reply || !reply.trim()) {
    throw new Error('Ollama returned an empty answer.');
  }

  return reply.trim();
}

// --------------------------------------------------
// MERGE RESULTS WITHOUT DUPLICATING DOCUMENT CHUNKS
// --------------------------------------------------

function mergeResults(...resultGroups) {
  const unique = new Map();

  for (const group of resultGroups) {
    for (const item of group) {
      const key = item.id ??
        `${item.payload?.file_name}-${item.payload?.page}-${item.payload?.chunk_number}`;

      if (!unique.has(key)) {
        unique.set(key, item);
      }
    }
  }

  return Array.from(unique.values());
}

// --------------------------------------------------
// FORMAT SOURCE INFORMATION
// --------------------------------------------------

function buildSources(results) {
  return results.map(item => ({
    file_name:
      item.payload.file_name ||
      item.payload.source ||
      'Institute360_Chatbot_Knowledge_Base.pdf',

    dataset: COLLECTION_NAME,

    row_number: item.payload.page ?? null
  }));
}

// --------------------------------------------------
// HANDLE MIXED FEATURES + PRICING QUESTIONS
// --------------------------------------------------

async function handleMixedQuestion(question) {
  console.log('Mixed question detected.');
  console.log('Separating feature and pricing retrieval.');

  const featureQuestion =
    'What are the main features of Institute360?';

  const pricingQuestion =
    'What is the monthly subscription price and monthly charges for Institute360?';

  // Retrieve each topic independently.
  const [featureResults, pricingResults] = await Promise.all([
    retrieveRelevantResults(featureQuestion),
    retrieveRelevantResults(pricingQuestion)
  ]);

  console.log('Feature chunks:', featureResults.length);
  console.log('Pricing chunks:', pricingResults.length);

  // Generate feature answer independently.
  let featureAnswer;

  if (featureResults.length > 0) {
    const featureContext = buildContext(featureResults);

    featureAnswer = await generateAnswer(
      featureQuestion,
      featureContext
    );
  } else {
    featureAnswer =
      'I could not find the main features in the Institute360 marketing knowledge base.';
  }

  // Handle pricing independently.
  let pricingAnswer;

  if (pricingResults.length === 0) {
    pricingAnswer =
      'Monthly subscription pricing is not specified in the Institute360 marketing knowledge base.';

  } else {
    const pricingContext = buildContext(pricingResults);

    if (pricingIsUnavailable(pricingContext)) {
      pricingAnswer =
        'Monthly subscription pricing is not specified in the Institute360 marketing knowledge base.';

    } else {
      const generatedPricingAnswer = await generateAnswer(
        pricingQuestion,
        pricingContext
      );

      if (
        /could not find|not specified|not provided|not stated|not available/i
          .test(generatedPricingAnswer)
      ) {
        pricingAnswer =
          'Monthly subscription pricing is not specified in the Institute360 marketing knowledge base.';
      } else {
        pricingAnswer = generatedPricingAnswer;
      }
    }
  }

  const combinedResults = mergeResults(
    featureResults,
    pricingResults
  );

  return {
    reply:
      `Main features of Institute360:\n\n${featureAnswer}\n\n` +
      `Monthly subscription price:\n\n${pricingAnswer}`,

    sources: buildSources(combinedResults)
  };
}

// --------------------------------------------------
// CHAT API WITH DOCUMENT RAG
// --------------------------------------------------

app.post('/api/chat', async (req, res) => {
  const { message, session_id } = req.body || {};

  if (
    typeof message !== 'string' ||
    !message.trim() ||
    message.length > 2000
  ) {
    return res.status(400).json({
      success: false,
      error: 'A valid message between 1 and 2000 characters is required.'
    });
  }

  const question = message.trim();

  const currentSessionId =
    typeof session_id === 'string' && session_id.trim()
      ? session_id
      : crypto.randomUUID();

  try {
    console.log('\n----------------------------------------');
    console.log('Institute360 RAG Chat');
    console.log('Question:', question);
    console.log('Session:', currentSessionId);

    // SPECIAL HANDLING FOR MIXED QUESTIONS
    if (isMixedFeaturePricingQuestion(question)) {
      console.log('[SPECIAL] Mixed question processing...');

      const result = await handleMixedQuestion(question);

      return res.json({
        success: true,
        reply: result.reply,
        session_id: currentSessionId,
        sources: result.sources
      });
    }

    // NORMAL RAG QUESTION PROCESSING

    console.log('[1/3] Generating question embedding...');

    const relevantResults =
      await retrieveRelevantResults(question);

    console.log('[2/3] Searching Qdrant...');

    if (relevantResults.length === 0) {
      console.log('No relevant PDF information found.');

      return res.json({
        success: true,
        reply:
          'I could not find this information in the Institute360 marketing knowledge base.',
        session_id: currentSessionId,
        sources: []
      });
    }

    console.log(
      `Retrieved ${relevantResults.length} relevant chunks.`
    );

    const context = buildContext(relevantResults);

    console.log('[3/3] Generating grounded answer...');

    const reply = await generateAnswer(question, context);

    const sources = buildSources(relevantResults);

    console.log('Answer generated successfully.');

    return res.json({
      success: true,
      reply,
      session_id: currentSessionId,
      sources
    });

  } catch (error) {
    console.error('RAG Chat Error:', error.message);

    return res.status(500).json({
      success: false,
      error: error.message ||
        'Unable to process your question.'
    });
  }
});

// --------------------------------------------------
// START SERVER
// --------------------------------------------------

app.listen(PORT, () => {
  console.log('========================================');
  console.log('INSTITUTE360 RAG CHATBOT');
  console.log('========================================');
  console.log(`API: http://localhost:${PORT}`);
  console.log(`Model: ${GENERATION_MODEL}`);
  console.log(`Embedding: ${EMBEDDING_MODEL}`);
  console.log(`Qdrant: ${COLLECTION_NAME}`);
  console.log('========================================');
});
